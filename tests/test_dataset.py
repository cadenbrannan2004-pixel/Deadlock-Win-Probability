"""Offline end-to-end checks on the M1-5 replay fixture."""

import json
from datetime import UTC, datetime

import duckdb
import httpx
import pytest

from soulledger.api import DeadlockAPIClient
from soulledger.assets import AssetTable, GameAssets, Hero, Item, Slot
from soulledger.dataset import build_dataset


@pytest.fixture
def dataset(tmp_path, match_rows):
    assets = GameAssets(
        AssetTable(Hero(i, str(i), None, None, True) for i in range(1, 45)),
        AssetTable(
            Item(i, str(i), Slot.WEAPON, 800, 1, None, True) for i in (101, 102)
        ),
        AssetTable([]),
    )
    # IDs decrease as time increases. Keep starts tied at the nominal train boundary.
    rows = []
    for i, minute in enumerate([0, 1, 2, 3, 4, 5, 6, 7, 7, 8, 9]):
        start = datetime(2026, 12, 16, 23, 55, tzinfo=UTC).timestamp() + minute * 60
        for row in match_rows:
            rows.append(
                dict(
                    row,
                    match_id=100 - i,
                    start_time=datetime.fromtimestamp(start, UTC),
                    duration_s=180 if i % 2 == 0 else 181,
                    winning_team="Team0" if i % 2 == 0 else "Team1",
                )
            )
    # A newer partial match must not use up the limit.
    rows.append(dict(rows[-1], match_id=999))
    requests = []

    def replay(request):
        requests.append(request)
        return httpx.Response(200, json=[])

    with (
        duckdb.connect() as db,
        DeadlockAPIClient(
            cache_dir=tmp_path, transport=httpx.MockTransport(replay)
        ) as client,
    ):
        db.execute(
            "CREATE TABLE match_player AS SELECT unnest(?, recursive:=true)", [rows]
        )

        # The latest complete match starts exactly 90 minutes before the watermark.
        db.execute("CREATE TABLE loaded_files AS SELECT ? AS hi", [int(start) + 5401])

        def build(limit=None, *, sample=None):
            path = tmp_path / "training.parquet"
            count = build_dataset(db, client, assets, path, limit=limit, sample=sample)
            metadata = json.loads(path.with_suffix(".json").read_text())
            assert count == metadata["rows"]
            db.read_parquet(str(path)).create_view("snapshots", replace=True)
            return metadata

        yield db, build, requests


def test_chronological_splits_and_cached_daily_priors(dataset, monkeypatch):
    monkeypatch.setattr("soulledger.dataset.CHUNK_ROWS", 5)
    db, build, requests = dataset
    metadata = build()
    assert db.sql("SELECT count(DISTINCT match_id) FROM snapshots").fetchall() == [
        (11,)
    ]
    assert not db.sql(
        "SELECT match_id FROM snapshots GROUP BY match_id HAVING count(DISTINCT split)>1"
    ).fetchall()
    train, valid, test = db.sql("""
        SELECT split, min(epoch(start_time)), max(epoch(start_time)), count(DISTINCT match_id)
        FROM snapshots JOIN match_player USING (match_id)
        GROUP BY split ORDER BY 2
    """).fetchall()
    assert [train[0], valid[0], test[0]] == ["train", "valid", "test"]
    assert train[2] < valid[1] <= valid[2] < test[1]
    assert metadata["hero_ids"] == list(range(1, 45))
    assert metadata["valid_start_unix"] == valid[1]
    assert metadata["test_start_unix"] == test[1]
    assert metadata["match_counts"] == {row[0]: row[3] for row in (train, valid, test)}
    assert len(requests) == 4
    assert {int(r.url.params["max_unix_timestamp"]) for r in requests} == {
        1797379199,
        1797465599,
    }


def test_excludes_entire_final_minute_and_keeps_draft(dataset):
    db, build, _ = dataset
    build()
    assert db.sql("""
        SELECT match_id, list(t ORDER BY t) FROM snapshots
        WHERE match_id IN (99,100) GROUP BY match_id ORDER BY match_id
    """).fetchall() == [(99, [0, 60, 120]), (100, [0, 60])]
    assert not db.sql("""
        SELECT 1 FROM snapshots JOIN match_player USING (match_id)
        WHERE t >= duration_s - 60 OR t != time_s OR t % 60 != 0
           OR team0_won != (winning_team='Team0')
    """).fetchall()
    assert db.sql(
        "SELECT team0_net_worth, team0_sample_age_s_1 FROM snapshots WHERE match_id=100 ORDER BY t"
    ).fetchall() == [(None, None), (621, 20)]
    columns = db.table("snapshots").columns
    assert len(columns) == 113
    assert not any("neutral_kills" in column for column in columns)
    assert not {"duration_s", "winning_team", "start_time"}.intersection(columns)


def test_limit_selects_recent_complete_matches_and_label_is_isolated(dataset):
    db, build, _ = dataset
    metadata = build(1)
    assert metadata["match_counts"] == {"train": 1, "valid": 0, "test": 0}
    before = db.sql("SELECT * FROM snapshots ORDER BY t").fetchall()
    assert {row[0] for row in before} == {90}
    db.execute("UPDATE match_player SET winning_team='Team1' WHERE match_id=90")
    build(1)
    after = db.sql("SELECT * FROM snapshots ORDER BY t").fetchall()
    for a, b in zip(before, after, strict=True):
        assert a[-2] is True and b[-2] is False
        assert a[:-2] == b[:-2]


def test_watermark_filter_precedes_limit(dataset):
    db, build, _ = dataset
    db.execute("UPDATE loaded_files SET hi = hi - 1")
    build(1)
    assert db.sql("SELECT DISTINCT match_id FROM snapshots").fetchall() == [(91,)]


def test_skips_and_counts_matches_with_unknown_heroes(dataset):
    db, build, _ = dataset
    db.execute(
        "UPDATE match_player SET hero_id = 45 WHERE match_id = 95 AND player_slot = 1"
    )
    metadata = build()
    assert metadata["skipped_unknown_heroes"] == 1
    assert sum(metadata["match_counts"].values()) == 10
    assert not db.sql("SELECT 1 FROM snapshots WHERE match_id = 95").fetchall()


def test_unknown_heroes_are_dropped_before_limit(dataset):
    db, build, _ = dataset
    db.execute("UPDATE match_player SET hero_id = 45 WHERE match_id = 90")
    metadata = build(1)
    assert metadata["skipped_unknown_heroes"] == 1
    assert db.sql("SELECT DISTINCT match_id FROM snapshots").fetchall() == [(91,)]


@pytest.mark.parametrize("limit", [0, -1])
def test_invalid_limit(dataset, limit):
    _, build, _ = dataset
    with pytest.raises(ValueError, match="positive"):
        build(limit)


def test_no_eligible_matches(dataset):
    db, build, _ = dataset
    db.execute("UPDATE loaded_files SET hi = hi - 3600")
    with pytest.raises(ValueError, match="No complete matches"):
        build()


def test_sample_spans_history_with_whole_matches_in_stable_order(dataset):
    db, build, _ = dataset
    metadata = build(sample=5)
    assert metadata["available_matches"] == 11
    # Midpoints at ranks 1, 3, 5, 7 and 9, including one of the tied starts.
    query = """
        SELECT match_id, split, list(t ORDER BY t) FROM snapshots
        GROUP BY match_id, split ORDER BY match_id DESC
    """
    expected = [
        (99, "train", [0, 60, 120]),
        (97, "train", [0, 60, 120]),
        (95, "train", [0, 60, 120]),
        (92, "valid", [0, 60]),
        (91, "test", [0, 60, 120]),
    ]
    assert db.sql(query).fetchall() == expected
    db.execute(
        "CREATE OR REPLACE TABLE match_player AS FROM match_player ORDER BY match_id"
    )
    assert build(sample=5) == metadata
    assert db.sql(query).fetchall() == expected


def test_sample_caps_at_eligible_matches(dataset):
    db, build, _ = dataset
    db.execute("UPDATE match_player SET hero_id = 45 WHERE match_id = 95")
    metadata = build(sample=11)
    assert metadata["available_matches"] == sum(metadata["match_counts"].values()) == 10
    assert metadata["skipped_unknown_heroes"] == 1
    with pytest.raises(ValueError, match="positive"):
        build(sample=0)
    with pytest.raises(ValueError, match="either"):
        build(2, sample=1)
