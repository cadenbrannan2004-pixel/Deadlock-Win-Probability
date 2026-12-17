# SoulLedger

Live companion, win probability and build advisor for Deadlock (Python package `soulledger`), built on match data from the
[Deadlock API](https://deadlock-api.com) data lake.

**Start with [docs/BIBLE.md](docs/BIBLE.md).** It covers the vision, architecture, milestones,
decisions and live project status. AI agents: read [AGENTS.md](AGENTS.md) first.

## Setup

Needs Python 3.11 or newer.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

## Common commands

```bash
make check        # lint, format check, tests, Bible sync check (what CI runs)
make format       # auto-fix formatting and lint issues
make sync-bible   # regenerate the live status in docs/BIBLE.md
.venv/bin/python -m soulledger.ingest   # download and summarize the data lake manifest
```

Settings can go in a `.env` file at the repo root: `SOULLEDGER_DATA_LAKE_URL`, `SOULLEDGER_DATA_DIR`,
`SOULLEDGER_API_URL` and `SOULLEDGER_API_KEY` (optional; raises the live API's rate limits).
The old `DLWIN_*` names still work as a fallback.
