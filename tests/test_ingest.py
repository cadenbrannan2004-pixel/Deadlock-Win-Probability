"""Small local Parquet exports, including literal dotted array columns."""

import duckdb
import pytest

from soulledger.ingest import COLUMNS, candidates, ingest

END = 200_000
START = END - 86400


def parquet(path, rows):
    columns = {
        "match_id": "m",
        "account_id": "a",
        "created_at": "to_timestamp(created)",
        "start_time": "to_timestamp(started)",
        "items.item_id": "[item]",
        "stats.time_stamp_s": "[0,60]",
    }
    projection = ", ".join(
        f'''{columns.get(name, "0")} AS "{name}"''' for name in COLUMNS
    )
    with duckdb.connect() as db:
        db.execute(
            "CREATE TABLE players (m INT, a INT, started BIGINT, created BIGINT, item INT)"
        )
        db.executemany("INSERT INTO players VALUES (?,?,?,?,?)", rows)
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
    )
    assert list(candidates(manifest["tables"]["match_player"], START, END)) == [
        ("late", START, END),
        ("boundary", START, START + 1),
        ("unknown", START, END),
    ]


def test_invalid_days(tmp_path):
    with pytest.raises(ValueError, match="positive"):
        ingest({}, 0, tmp_path / "db.duckdb")


def test_interrupted_batch_resumes_at_failed_file(tmp_path):
    path = tmp_path / "db.duckdb"
    first = tmp_path / "first.parquet"
    parquet(first, [(1, 1, START, START, 1)])
    manifest = export(tmp_path, {"key": first.name}, {"key": "second.parquet"})
    with pytest.raises(duckdb.IOException):
        ingest(manifest, 1, path)
    first.unlink()
    parquet(tmp_path / "second.parquet", [(2, 2, START, START, 2)])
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
