"""Build chronological Team0 training snapshots from the Normal match database."""

import argparse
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

MAX_MATCH_SECONDS = 90 * 60
CHUNK_ROWS = 8192

# Select whole matches before limiting. The label stays in this metadata query.
# Matches with a hero outside the catalog are dropped (and counted) before the limit and
# the split boundaries, so a new hero clustered in recent games cannot shrink the test split.
_MATCHES = """
WITH complete AS (
    SELECT match_id, floor(min(epoch(start_time)))::BIGINT AS started,
           min(duration_s) AS duration, min(winning_team) = 'Team0' AS won,
           bool_and(list_contains($heroes, hero_id)) AS known
    FROM match_player
    GROUP BY match_id
    HAVING count(*) = 12 AND count(DISTINCT player_slot) = 12
       AND count(*) FILTER (team = 'Team0') = 6 AND count(*) FILTER (team = 'Team1') = 6
       AND count(start_time) = 12 AND min(start_time) = max(start_time)
       AND count(duration_s) = 12 AND min(duration_s) = max(duration_s) AND min(duration_s) > 60
       AND count(winning_team) = 12 AND min(winning_team) = max(winning_team)
       AND min(winning_team) IN ('Team0', 'Team1')
       AND max(epoch(start_time)) <= (SELECT max(hi) - 1 FROM loaded_files) - $buffer
), totals AS (
    SELECT countif(NOT known) AS skipped, countif(known) AS available FROM complete
)
SELECT match_id, started, duration, won, skipped, available
FROM complete CROSS JOIN totals
WHERE known
ORDER BY started DESC, match_id DESC LIMIT $limit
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


def _write_chunk(db, path: Path, schema: dict[str, str], rows: list[tuple]) -> None:
    columns = ", ".join(
        f'unnest(?::{kind}[]) AS "{name}"' for name, kind in schema.items()
    )
    db.execute(
        f"COPY (SELECT {columns}) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)",
        [*zip(*rows, strict=True), str(path)],
    )
    rows.clear()


def build_dataset(
    db: duckdb.DuckDBPyConnection,
    client: DeadlockAPIClient,
    assets: GameAssets,
    output: Path,
    *,
    limit: int | None = None,
    sample: int | None = None,
) -> int:
    """Write bounded Parquet chunks, then combine them into one training file."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    if sample is not None:
        if sample < 1:
            raise ValueError("sample must be positive")
        if limit is not None:
            raise ValueError("Choose either limit or sample")
    heroes = sorted(h.id for h in assets.heroes.by_id.values() if h.selectable)
    selected = db.execute(
        _MATCHES, {"heroes": heroes, "buffer": MAX_MATCH_SECONDS, "limit": limit}
    ).fetchall()
    if not selected:
        raise ValueError("No complete matches with more than 60 seconds")
    unknown_heroes, available = selected[0][4:]
    if sample is not None and sample < available:
        # Take the midpoint of each equal-sized interval in chronological rank.
        # Ties are ordered by match ID, so input storage order cannot change the sample.
        selected = [
            selected[(2 * i + 1) * available // (2 * sample)] for i in range(sample)
        ]
    matches = {
        mid: (start, duration, won) for mid, start, duration, won, _, _ in selected
    }
    valid, test = _boundaries([start for start, _, _ in matches.values()])
    counts = dict.fromkeys(("train", "valid", "test"), 0)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as work:
        parquet = Path(work) / output.name
        chunks = Path(work) / "chunks"
        chunks.mkdir()
        rows = []
        n = 0
        # Keep the read cursor open while writing chunks on a second connection.
        with db.cursor() as writer:
            for replay in _replays(db, list(matches), assets):
                start, duration, won = matches[replay.match_id]
                priors = build_priors(client, start, assets)
                split = "train"
                if test is not None and start >= test:
                    split = "test"
                elif valid is not None and start >= valid:
                    split = "valid"
                counts[split] += 1
                for t in range(0, duration - 60, 60):
                    vector = snapshot(replay.state_at(t), t, priors)
                    if n == 0:
                        schema = _schema(vector)
                    rows.append((replay.match_id, t, *vector.values(), won, split))
                    n += 1
                    if len(rows) == CHUNK_ROWS:
                        _write_chunk(writer, chunks / f"{n:012d}.parquet", schema, rows)
            if rows:
                _write_chunk(writer, chunks / f"{n:012d}.parquet", schema, rows)

        db.execute(
            """COPY (SELECT * FROM read_parquet(?))
                      TO ? (FORMAT PARQUET, COMPRESSION ZSTD)""",
            [str(chunks / "*.parquet"), str(parquet)],
        )
        metadata = {
            "hero_ids": priors.hero_ids,
            "valid_start_unix": valid,
            "test_start_unix": test,
            "available_matches": available,
            "match_counts": counts,
            "skipped_unknown_heroes": unknown_heroes,
            "rows": n,
        }
        sidecar = parquet.with_suffix(".json")
        sidecar.write_text(json.dumps(metadata, indent=2) + "\n")
        parquet.replace(output)
        sidecar.replace(output.with_suffix(".json"))
    return n


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--limit", type=int, help="use only the N most recent complete matches"
    )
    selection.add_argument(
        "--sample",
        type=int,
        help="take up to N whole matches evenly across eligible history",
    )
    args = parser.parse_args()
    if args.sample is not None and args.sample < 1:
        parser.error("--sample must be positive")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    start = perf_counter()
    name = f"training-{args.limit}" if args.limit else "training"
    if args.sample:
        name = f"training-sample-{args.sample}"
    output = config.PROCESSED_DIR / f"{name}.parquet"
    with (
        duckdb.connect(
            str(config.PROCESSED_DIR / "matches-normal.duckdb"), read_only=True
        ) as db,
        DeadlockAPIClient() as client,
    ):
        db.execute("SET threads = 4")
        db.execute("SET memory_limit = '2GB'")
        rows = build_dataset(
            db,
            client,
            load_assets(client),
            output,
            limit=args.limit,
            sample=args.sample,
        )
    print(
        f"{rows:,} rows in {output} ({output.stat().st_size:,} bytes, {perf_counter() - start:.2f} s)"
    )


if __name__ == "__main__":
    main()
