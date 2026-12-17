"""Build chronological Team0 training snapshots from the Normal match database."""

import argparse
import csv
import json
from bisect import bisect_left
from collections.abc import Iterator, Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import duckdb

from soulledger import config, timeline
from soulledger.api import DeadlockAPIClient
from soulledger.assets import GameAssets, load_assets
from soulledger.features import build_priors, snapshot

# Select whole matches before limiting. The label stays in this metadata query.
_MATCHES = """
SELECT match_id, min(epoch(start_time))::BIGINT, min(duration_s), min(winning_team) = 'Team0'
FROM match_player
GROUP BY match_id
HAVING count(*) = 12 AND count(DISTINCT player_slot) = 12
   AND count(*) FILTER (team = 'Team0') = 6 AND count(*) FILTER (team = 'Team1') = 6
   AND count(start_time) = 12 AND min(start_time) = max(start_time)
   AND count(duration_s) = 12 AND min(duration_s) = max(duration_s) AND min(duration_s) > 60
   AND count(winning_team) = 12 AND min(winning_team) = max(winning_team)
   AND min(winning_team) IN ('Team0', 'Team1')
ORDER BY 2 DESC, match_id DESC LIMIT ?
"""


def _boundaries(starts: list[int]) -> tuple[int | None, int | None]:
    """Approximate 80/10/10 by match, keeping equal start times together."""
    times = sorted(starts)
    distinct = sorted(set(times))
    if len(distinct) < 3:
        return None, None  # Tiny smoke runs are training-only.
    valid = bisect_left(distinct, times[len(times) * 8 // 10])
    test = bisect_left(distinct, times[len(times) * 9 // 10])
    valid = min(max(1, valid), len(distinct) - 2)
    test = min(max(valid + 1, test), len(distinct) - 1)
    return distinct[valid], distinct[test]


def _replays(
    db: duckdb.DuckDBPyConnection, ids: list[int], assets: GameAssets
) -> Iterator[timeline.Timeline]:
    # Bound DuckDB's sort of the nested arrays. Only one roster crosses into Python at a time.
    batch_size = 4096
    for offset in range(0, len(ids), batch_size):
        db.execute(
            f"""
            SELECT {timeline.PROJECTION} FROM match_player
            WHERE match_id IN (SELECT unnest(?))
            ORDER BY match_id
            """,
            [ids[offset : offset + batch_size]],
        )
        while rows := db.fetchmany(12):
            yield timeline.Timeline(
                (dict(zip(timeline.COLUMNS, row, strict=True)) for row in rows),
                item_ids=assets.items.by_id.keys(),
            )


def _schema(vector: Mapping[str, int | float | None]) -> dict[str, str]:
    # Explicit types keep draft-only or all-null columns stable.
    return {
        "match_id": "BIGINT",
        "t": "INTEGER",
        **{key: "DOUBLE" if key.endswith("_rate") else "BIGINT" for key in vector},
        "team0_won": "BOOLEAN",
        "split": "VARCHAR",
    }


def build_dataset(
    db: duckdb.DuckDBPyConnection,
    client: DeadlockAPIClient,
    assets: GameAssets,
    output: Path,
    *,
    limit: int | None = None,
) -> int:
    """Stream complete matches to a temporary CSV, then encode typed Parquet."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    matches = {
        mid: (start, duration, won)
        for mid, start, duration, won in db.execute(_MATCHES, [limit]).fetchall()
    }
    if not matches:
        raise ValueError("No complete matches with more than 60 seconds")
    valid, test = _boundaries([start for start, _, _ in matches.values()])
    counts = dict.fromkeys(("train", "valid", "test"), 0)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as work:
        raw = Path(work) / "rows.csv"
        parquet = Path(work) / output.name
        n = 0
        with raw.open("w", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            for replay in _replays(db, list(matches), assets):
                start, duration, won = matches[replay.match_id]
                split = "train"
                if test is not None and start >= test:
                    split = "test"
                elif valid is not None and start >= valid:
                    split = "valid"
                counts[split] += 1
                priors = build_priors(client, start, assets)
                for t in range(0, duration - 60, 60):
                    vector = snapshot(replay.state_at(t), t, priors)
                    if n == 0:
                        schema = _schema(vector)
                    writer.writerow((replay.match_id, t, *vector.values(), won, split))
                    n += 1

        db.execute(
            """COPY (SELECT * FROM read_csv(?, auto_detect=false, header=false, columns=?))
                      TO ? (FORMAT PARQUET, COMPRESSION ZSTD)""",
            [str(raw), schema, str(parquet)],
        )
        metadata = {
            "valid_start_unix": valid,
            "test_start_unix": test,
            "match_counts": counts,
            "rows": n,
        }
        sidecar = parquet.with_suffix(".json")
        sidecar.write_text(json.dumps(metadata, indent=2) + "\n")
        parquet.replace(output)
        sidecar.replace(output.with_suffix(".json"))
    return n


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit", type=int, help="use only the N most recent complete matches"
    )
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    start = perf_counter()
    name = f"training-{args.limit}" if args.limit else "training"
    output = config.PROCESSED_DIR / f"{name}.parquet"
    with (
        duckdb.connect(
            str(config.PROCESSED_DIR / "matches-normal.duckdb"), read_only=True
        ) as db,
        DeadlockAPIClient() as client,
    ):
        rows = build_dataset(db, client, load_assets(client), output, limit=args.limit)
    print(
        f"{rows:,} rows in {output} ({output.stat().st_size:,} bytes, {perf_counter() - start:.2f} s)"
    )


if __name__ == "__main__":
    main()
