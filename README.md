# SoulLedger

Live companion, win probability and build advisor for Deadlock (Python package `soulledger`), built on match data from the
[Deadlock API](https://deadlock-api.com) data lake.

**Start with [docs/BIBLE.md](docs/BIBLE.md).** It covers the vision, architecture, milestones,
decisions and live project status. AI agents: read [AGENTS.md](AGENTS.md) first.

## Setup

Use Python 3.11 or newer and Node.js LTS (version in `.nvmrc`).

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
