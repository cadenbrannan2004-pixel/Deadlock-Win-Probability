"""Small local Parquet exports, including literal dotted array columns."""

from unittest.mock import Mock

import duckdb
import pytest

from soulledger.ingest import COLUMNS, candidates, ingest, load_file

END = 200_000
START = END - 86400


def parquet(path, rows):
    columns = {
        "match_id": "m",
        "game_mode": "mode",
        "account_id": "a",
        "created_at": "to_timestamp(created)",
        "start_time": "to_timestamp(started)",
        "items.item_id": "[item]",
        "death_details.game_time_s": "[37]",
        "death_details.killer_player_slot": "[8]",
        "stats.neutral_kills": "[0,2]",
        "stats.gold_lane_creep": "[0,120]",
        "stats.gold_neutral_creep": "[0,35]",
        "stats.time_stamp_s": "[0,60]",
    }
    projection = ", ".join(
        f'''{columns.get(name, "0")} AS "{name}"''' for name in COLUMNS
    )
    with duckdb.connect() as db:
        db.execute(
            "CREATE TABLE players (m INT, a INT, started BIGINT, created BIGINT, item INT, mode VARCHAR)"
        )
        db.executemany(
            "INSERT INTO players VALUES (?,?,?,?,?,?)",
            [(*row, "Normal") if len(row) == 5 else row for row in rows],
        )
        db.sql(f"SELECT {projection} FROM players").write_parquet(str(path))


def export(tmp_path, *files):
    return {
        "public_url": str(tmp_path),
        "tables": {
            "match_player": {
                "status": "ready",
                "watermark": "created_at",
                "watermark_hi": END - 1,
                "files": list(files),
            }
        },
    }


def test_window_dedupe_and_incremental_load(tmp_path):
    db_path = tmp_path / "db" / "matches.duckdb"
    base = tmp_path / "base.parquet"
    parquet(
        base,
        [
            (1, 10, START - 1, START, 1),
            (2, 20, START, START + 4, 4),
            (2, 20, START, START + 1, 1),
            (2, 21, START, START + 2, 2),
            (3, 30, END - 1, END - 1, 1),
            (4, 40, END, END, 1),
        ],
    )
    manifest = export(
        tmp_path, {"key": base.name}, {"key": "absent", "max_start_time": START - 1}
    )
    assert ingest(manifest, 1, db_path) == 1
    with duckdb.connect(str(db_path)) as db:
        assert db.execute(
            'SELECT match_id,account_id,"items.item_id" FROM match_player ORDER BY 1,2'
        ).fetchall() == [(2, 20, [4]), (2, 21, [2]), (3, 30, [1])]

        assert db.execute("""
            SELECT "death_details.game_time_s", "death_details.killer_player_slot",
                   "stats.neutral_kills", "stats.gold_lane_creep", "stats.gold_neutral_creep"
            FROM match_player LIMIT 1
        """).fetchone() == ([37], [8], [0, 2], [0, 120], [0, 35])

    base.unlink()
    assert ingest(manifest, 1, db_path) == 0
    parquet(
        tmp_path / "delta.parquet",
        [
            (2, 20, START, START + 3, 3),
            (2, 21, START, START + 6, 6),
        ],
    )
    manifest["tables"]["match_player"]["files"].append(
        {"key": "delta.parquet", "hi": END - 1}
    )
    assert ingest(manifest, 1, db_path) == 1
    with duckdb.connect(str(db_path)) as db:
        assert db.execute(
            'SELECT account_id, "items.item_id", "stats.time_stamp_s" FROM match_player ORDER BY 1'
        ).fetchall() == [(20, [4], [0, 60]), (21, [6], [0, 60]), (30, [1], [0, 60])]


def test_wider_window_backfills_partial_file(tmp_path):
    path = tmp_path / "db.duckdb"
    parquet(
        tmp_path / "data.parquet",
        [(1, 1, START - 1, START + 1, 1), (2, 2, START, START + 2, 2)],
    )
    manifest = export(tmp_path, {"key": "data.parquet", "hi": START + 2})
    assert ingest(manifest, 1, path) == 1
    assert ingest(manifest, 2, path) == 1
    manifest["tables"]["match_player"]["watermark_hi"] += 3600
    assert ingest(manifest, 2, path) == 0
    with duckdb.connect(str(path)) as db:
        assert db.execute("SELECT count(*) FROM match_player").fetchone() == (2,)


def test_file_selection_uses_creation_ceiling_only(tmp_path):
    manifest = export(
        tmp_path,
        {"key": "old", "hi": START - 1},
        {"key": "future", "min_start_time": END},
        {"key": "late", "lo": END + 10, "hi": END + 20},
        {"key": "boundary", "max_start_time": START},
        {"key": "unknown"},
        {"key": "nullable", "min_start_time": None, "max_start_time": None},
    )
    assert list(candidates(manifest["tables"]["match_player"], START, END)) == [
        ("late", START, END),
        ("boundary", START, START + 1),
        ("unknown", START, END),
        ("nullable", START, END),
    ]


def test_invalid_days(tmp_path):
    with pytest.raises(ValueError, match="positive"):
        ingest({}, 0, tmp_path / "db.duckdb")


def test_interrupted_batch_resumes_at_failed_file(tmp_path):
    path = tmp_path / "db.duckdb"
    first = tmp_path / "first.parquet"
    parquet(first, [(1, 1, START, START, 1)])
    manifest = export(tmp_path, {"key": first.name}, {"key": "second.parquet"})
    second = tmp_path / "second.parquet"
    parquet(second, [(2, 2, START, START, 2)])
    assert ingest(export(tmp_path, {"key": first.name}), 1, path) == 1
    first.unlink()
    with duckdb.connect(str(path)) as db:

        def interrupt_checkpoint(sql, *args):
            if sql.startswith("INSERT INTO loaded_files"):
                # The upsert is visible inside the transaction before interruption.
                assert db.execute("SELECT count(*) FROM match_player").fetchone() == (
                    2,
                )
                raise KeyboardInterrupt
            return db.execute(sql, *args)

        interrupted = Mock(wraps=db)
        interrupted.execute.side_effect = interrupt_checkpoint
        with pytest.raises(KeyboardInterrupt):
            load_file(interrupted, str(second), START, END)
        assert db.execute("SELECT match_id FROM match_player").fetchall() == [(1,)]
        assert db.execute("SELECT count(*) FROM loaded_files").fetchone() == (1,)

    assert ingest(manifest, 1, path) == 1
    with duckdb.connect(str(path)) as db:
        assert db.execute(
            "SELECT match_id FROM match_player ORDER BY 1"
        ).fetchall() == [(1,), (2,)]


def test_refuses_full_remote_scan(tmp_path):
    manifest = export(tmp_path, {"key": "a"}, {"key": "b"})
    manifest["public_url"] = "https://example.invalid"
    with pytest.raises(ValueError, match="every remote file"):
        ingest(manifest, 1, tmp_path / "db.duckdb")


def test_unready_export(tmp_path):
    manifest = export(tmp_path)
    manifest["tables"]["match_player"]["status"] = "building"
    with pytest.raises(ValueError, match="not ready"):
        ingest(manifest, 1, tmp_path / "db.duckdb")


def test_all_modes_includes_street_brawl(tmp_path):
    path = tmp_path / "db.duckdb"
    parquet(
        tmp_path / "mixed.parquet",
        [
            (1, 1, START, START, 1, "Normal"),
            (2, 2, START, START, 2, "StreetBrawl"),
        ],
    )
    manifest = export(tmp_path, {"key": "mixed.parquet"})
    assert ingest(manifest, 1, path) == 1
    with duckdb.connect(str(path)) as db:
        assert db.execute("SELECT game_mode FROM match_player").fetchall() == [
            ("Normal",)
        ]
    path = tmp_path / "all.duckdb"
    assert ingest(manifest, 1, path, all_modes=True) == 1
    assert ingest(manifest, 1, path, all_modes=True) == 0
    with duckdb.connect(str(path)) as db:
        assert db.execute(
            "SELECT game_mode FROM match_player ORDER BY 1"
        ).fetchall() == [("Normal",), ("StreetBrawl",)]


def test_cli_keeps_training_database_separate(tmp_path, monkeypatch):
    from soulledger import ingest as cli

    parquet(tmp_path / "street.parquet", [(1, 1, START, START, 1, "StreetBrawl")])
    manifest = export(tmp_path, {"key": "street.parquet"})
    monkeypatch.setattr(cli, "fetch_manifest", lambda: manifest)
    monkeypatch.setattr(cli.config, "PROCESSED_DIR", tmp_path)
    for flags in ([], ["--all-modes"]):
        monkeypatch.setattr("sys.argv", ["ingest", "--days", "1", *flags])
        cli.main()
    for name, count in [("matches-normal.duckdb", 0), ("matches.duckdb", 1)]:
        with duckdb.connect(str(tmp_path / name), read_only=True) as db:
            assert db.execute("SELECT count(*) FROM match_player").fetchone() == (
                count,
            )


def test_schema_change_requires_reload_even_for_checkpointed_file(tmp_path):
    path = tmp_path / "old.duckdb"
    parquet(tmp_path / "data.parquet", [(1, 1, START, START, 1)])
    manifest = export(tmp_path, {"key": "data.parquet"})
    ingest(manifest, 1, path)
    with duckdb.connect(str(path)) as db:
        db.execute("DROP INDEX player_key")
        db.execute('ALTER TABLE match_player DROP COLUMN "stats.neutral_kills"')
    with pytest.raises(ValueError, match=r"Delete .*old.duckdb and reload"):
        ingest(manifest, 1, path)
