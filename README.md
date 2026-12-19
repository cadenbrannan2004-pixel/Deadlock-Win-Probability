# SoulLedger

Live companion, win probability and build advisor for Deadlock (Python package `soulledger`), built on match data from the
[Deadlock API](https://deadlock-api.com) data lake.

**Start with [docs/BIBLE.md](docs/BIBLE.md).** It covers the vision, architecture, milestones,
decisions and live project status. AI agents: read [AGENTS.md](AGENTS.md) first.

## Setup

Use Python 3.11 or newer. Node.js 22.12+ works locally. CI uses the version pinned in `.nvmrc`.
On macOS, run `brew install libomp` first for LightGBM’s OpenMP runtime.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
# With nvm, run nvm install to select the pinned version.
npm ci --prefix web
```

## Try the Live Companion

Run `make web-dev` from the repository root and open the localhost URL printed by Vite
(usually http://localhost:5173). Click a portrait to replace a hero, choose **Your hero**
and click **View matchup**. Or select **Live match** and enter a positive match ID.
Both routes use simulated stats and example Build IDs. No backend or API key is needed.
The browser loads artwork from the asset CDN and uses a local fallback if unavailable.
Stop the server with Ctrl+C.

## Run the local API

From the repository root, start the service on localhost with

```bash
.venv/bin/python -m uvicorn soulledger.service.app:app --host 127.0.0.1
```

Open [the interactive docs](http://127.0.0.1:8000/docs) to try `GET /health`,
`GET /heroes` and `GET /items`. The [OpenAPI schema](http://127.0.0.1:8000/openapi.json)
describes all three responses. The lists include disabled heroes and legacy upgrades
so you can look up their IDs from match data. Filter on `selectable` for a hero
picker and `shopable` for purchases.

The first startup needs the Deadlock API to fill the disk cache. Each restart
refreshes entries at least 24 hours old. If a request fails or returns invalid
data, the service logs a warning and uses the last good copy. It retries stale
entries on the next startup.

After a game patch, stop the service and force a refresh for one startup with

```bash
SOULLEDGER_REFRESH_ASSETS=1 .venv/bin/python -m uvicorn soulledger.service.app:app --host 127.0.0.1
```

If there's no usable catalog, `/health` returns HTTP 200 with
`{"status":"degraded","assets_loaded":false}` and both lists return HTTP 503.
Check the startup log, restore access and restart the service to retry.

## Load recent match history

Run `.venv/bin/python -m soulledger.ingest --days 1` from the repo root. Replace 1
with a positive number of days. The window ends at the latest export watermark in the
[public data lake](https://deadlock-api.com/data-dumps). DuckDB reads selected Parquet
columns over HTTPS and may download its `httpfs` extension on first use. Even a single
day can require gigabytes of traffic.

Query `match_player` in `data/processed/matches-normal.duckdb` for Normal games.
Add `--all-modes` to include StreetBrawl and other modes in the separate
`data/processed/matches.duckdb` database. Rerun the same command after
an interruption to resume. Completed file ranges are skipped and older history stays
in the database. Filter by `start_time` when querying a specific period.

Budget about 0.7 GiB per day for Normal games, roughly 20 GB for 30 days.
A new lake generation (e.g. `g3` → `g4`) changes file URLs and re-downloads every file
in the requested window. Deduplication keeps the newest row per match and account.

## Build training snapshots

After Normal ingest, run `.venv/bin/python -m soulledger.dataset --limit 2000`
for the latest 2,000 eligible matches. The builder skips starts less than 90 minutes
before the loaded watermark to reduce bias toward short games. This writes `data/processed/training-2000.parquet`
and `training-2000.json` with split boundaries and counts. Omit the limit to build
`training.parquet` and `training.json` from all eligible matches. The first run
fetches assets and historical analytics for each uncached match day.

## Train the win model

For multi-day history on an 8 GB machine, sample whole matches across all eligible
starts. The example uses the M2-8 sample size. Use a fresh Normal database if you
want exactly the requested window, since ingest retains earlier matches.

```bash
.venv/bin/python -m soulledger.dataset --sample 116510
.venv/bin/python -m soulledger.train_win_model data/processed/training-sample-116510.parquet
.venv/bin/python scripts/plot_calibration.py
```

Training saves the calibrated model, the M2-3 baseline refitted on the same dataset
and their metrics under `models/`. Without a dataset argument it reads the full
`data/processed/training.parquet`. Plotting uses the development
dependency Matplotlib and writes four test diagrams to `docs/calibration/`.
See [M2-8 results](docs/ARCHITECTURE.md#multi-day-retrain-m2-8) for the split
and weighting rules.

## Common commands

```bash
make check        # Python checks, Bible sync, web type check, tests and build
make web-assets   # refresh the committed demo catalog from the API (online)
make format       # auto-fix formatting and lint issues
make sync-bible   # regenerate the live status in docs/BIBLE.md
.venv/bin/python -m soulledger.ingest   # download and summarize the data lake manifest
```

Settings can go in a `.env` file at the repo root: `SOULLEDGER_DATA_LAKE_URL`, `SOULLEDGER_DATA_DIR`,
`SOULLEDGER_API_URL` and `SOULLEDGER_API_KEY` (optional; raises the live API's rate limits).
The old `DLWIN_*` names still work as a fallback.
