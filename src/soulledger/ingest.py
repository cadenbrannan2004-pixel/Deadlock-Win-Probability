import argparse
import json
from pathlib import Path

import duckdb
import httpx

from soulledger import config


def fetch_manifest() -> dict:
    response = httpx.get(config.MANIFEST_URL, timeout=30, follow_redirects=True)
    response.raise_for_status()
    manifest = response.json()
    config.RAW_DIR.mkdir(parents=True, exist_ok=True)
    out_path = config.RAW_DIR / "manifest.json"
    out_path.write_text(json.dumps(manifest, indent=2))
    print(f"Saved the manifest to {out_path}\n")
    return manifest


def describe(value, indent: int = 0, max_keys: int = 20) -> None:
    pad = "  " * indent

    if isinstance(value, dict):
        items = list(value.items())
        for key, child in items[:max_keys]:
            if isinstance(child, (dict, list)):
                print(f"{pad}{key}:")
                describe(child, indent + 1, max_keys)
            else:
                print(f"{pad}{key} = {child!r}"[:120])
        if len(items) > max_keys:
            print(f"{pad}... and {len(items) - max_keys} more keys")

    elif isinstance(value, list):
        print(f"{pad}[{len(value)} items, showing the first]")
        if value:
            describe(value[0], indent + 1, max_keys)

    else:
        print(f"{pad}{value!r}"[:120])


# Dotted names are literal Parquet columns containing parallel lists.
COLUMNS = """
match_id account_id start_time created_at duration_s game_mode match_mode
game_mode_version winning_team match_outcome team player_slot hero_id assigned_lane
average_badge_team0 average_badge_team1 abandon_match_time_s
items.item_id items.game_time_s items.sold_time_s items.flags items.imbued_ability_id
death_details.game_time_s death_details.killer_player_slot
stats.neutral_kills stats.gold_lane_creep stats.gold_neutral_creep
stats.time_stamp_s stats.net_worth stats.kills stats.deaths stats.assists
stats.creep_kills stats.denies stats.level stats.player_damage stats.boss_damage
objectives.destroyed_time_s objectives.team_objective objectives.team
mid_boss.destroyed_time_s mid_boss.team_killed mid_boss.team_claimed
""".split()
PROJECTION = ", ".join(f'"{name}"' for name in COLUMNS)


def candidates(table: dict, start: int, end: int):
    """Intersect [start, end) with inclusive file bounds (Unix seconds)."""
    for file in table["files"]:
        earliest = file.get("min_start_time")
        lower = start if earliest is None else max(start, earliest)
        # Residuals/deltas may export much older games. Only the creation
        # ceiling bounds match starts, never the creation floor.
        latest = file.get("max_start_time")
        if latest is None and table.get("watermark") == "created_at":
            latest = file.get("hi")
        upper = min(end, latest + 1) if latest is not None else end
        if lower < upper:
            yield file["key"], lower, upper


def load_file(
    db: duckdb.DuckDBPyConnection,
    source: str,
    start: int,
    end: int,
    *,
    all_modes: bool = False,
) -> bool:
    if db.execute(
        "SELECT 1 FROM loaded_files WHERE source = ? AND lo <= ? AND hi >= ?",
        [source, start, end],
    ).fetchone():
        return False

    db.begin()
    try:
        db.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE incoming AS
            SELECT {PROJECTION} FROM read_parquet(?)
            WHERE start_time >= to_timestamp(?) AND start_time < to_timestamp(?)
              AND (? OR game_mode = 'Normal')
            QUALIFY row_number() OVER (
                PARTITION BY match_id, account_id ORDER BY created_at DESC
            ) = 1
        """,
            [source, start, end, all_modes],
        )
        db.execute("CREATE TABLE IF NOT EXISTS match_player AS FROM incoming LIMIT 0")
        db.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS player_key
            ON match_player(match_id, account_id)
        """)
        db.execute("""
            INSERT OR REPLACE INTO match_player
            SELECT i.* FROM incoming i
            WHERE NOT EXISTS (
                SELECT 1 FROM match_player p
                WHERE p.match_id = i.match_id AND p.account_id = i.account_id
                  AND p.created_at >= i.created_at
            )
        """)
        db.execute(
            "INSERT INTO loaded_files VALUES (?, ?, ?)",
            [source, start, end],
        )
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return True


def ingest(
    manifest: dict, days: int, database: Path, *, all_modes: bool = False
) -> int:
    """Append the last N exported days, returning the number of files scanned."""
    if days < 1:
        raise ValueError("days must be positive")
    table = manifest["tables"]["match_player"]
    if table["status"] != "ready":
        raise ValueError("match_player export is not ready")
    end = table["watermark_hi"] + 1
    start = end - days * 86400
    files = list(candidates(table, start, end))
    root = manifest["public_url"].rstrip("/")
    if (
        root.startswith(("https://", "http://"))
        and files
        and len(files) == len(table["files"])
    ):
        raise ValueError(
            "Window would scan every remote file. Reduce --days or check manifest bounds."
        )
    database.parent.mkdir(parents=True, exist_ok=True)
    scanned = 0
    with duckdb.connect(str(database)) as db:
        if ("match_player",) in db.execute("SHOW TABLES").fetchall():
            if db.table("match_player").columns != COLUMNS:
                raise ValueError(
                    f"match_player columns changed. Delete {database} and reload."
                )
        db.execute("SET threads = 4")
        db.execute("SET TimeZone = 'UTC'")
        db.execute(
            "CREATE TABLE IF NOT EXISTS loaded_files(source VARCHAR, lo BIGINT, hi BIGINT)"
        )
        for i, (key, lo, hi) in enumerate(files, 1):
            source = f"{root}/{key}"
            if load_file(db, source, lo, hi, all_modes=all_modes):
                scanned += 1
                print(f"[{i}/{len(files)}] Loaded {key}", flush=True)
    return scanned


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Describe the lake or ingest recent match players."
    )
    parser.add_argument("--days", type=int, help="days ending at the export watermark")
    parser.add_argument(
        "--all-modes",
        action="store_true",
        help="include non-Normal games in a separate database",
    )
    args = parser.parse_args()
    if args.days is None:
        describe(fetch_manifest())
    elif args.days < 1:
        parser.error("--days must be positive")
    else:
        filename = "matches.duckdb" if args.all_modes else "matches-normal.duckdb"
        database = config.PROCESSED_DIR / filename
        scanned = ingest(
            fetch_manifest(), args.days, database, all_modes=args.all_modes
        )
        print(f"Loaded {scanned} files into {database}")


if __name__ == "__main__":
    main()
