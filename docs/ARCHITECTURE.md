# Architecture

What exists today and what is planned. The module inventory in [BIBLE.md](BIBLE.md#live-status)
shows which files are implemented and which are still empty stubs.

## Today: scaffold

```
Deadlock API data lake ──HTTP──▶ dlwin.ingest ──▶ data/raw/manifest.json
       (DuckLake manifest)             │
                                       └── dlwin.config (URLs, data paths, .env)
```

| Piece | Where | What it does |
|---|---|---|
| Config | `src/dlwin/config.py` | Loads `.env` from the repo root. Exposes `DATA_LAKE_URL` (env `DLWIN_DATA_LAKE_URL`, default `https://data.deadlock-api.com`), `MANIFEST_URL`, and the `DATA_DIR`, `RAW_DIR` and `PROCESSED_DIR` paths (env `DLWIN_DATA_DIR`, default `data`). |
| Manifest ingest | `src/dlwin/ingest.py` | `fetch_manifest()` downloads the data lake's `v1/manifest.json` with `httpx` and saves a snapshot to `data/raw/manifest.json`. `describe()` prints a truncated tree of it. Run it with `python -m dlwin.ingest`. |
| Storage | `data/raw/`, `data/processed/` | Local files, git-ignored. DuckDB (already a dependency) is the planned query engine for the lake's tables. |

## Planned layers

Every file below exists as an empty stub. What each one does gets decided when its milestone
is defined with the owner.

| Layer | Where | Planned role |
|---|---|---|
| Features | `src/dlwin/features.py` | Turn raw match data into model features |
| Training | `src/dlwin/train_win_model.py` | Train and evaluate the win probability model; artifacts go in `models/` |
| Explain | `src/dlwin/explain.py` | Explain a prediction: which factors move the win chance |
| Recommender | `src/dlwin/recommender.py` | Suggest builds and items that raise the win chance |
| Service app | `src/dlwin/service/app.py` | HTTP API in front of the model and recommender |
| Live service | `src/dlwin/service/live.py` | Predictions for matches in progress |
| Web UI | `web/` | Front end (stack not chosen) |
| Notebooks | `notebooks/` | Exploration; nothing here is imported by the package |

## Tooling

| Piece | Where |
|---|---|
| Lint and format | `ruff`, configured in `pyproject.toml` |
| Tests | `pytest`, in `tests/` |
| Bible sync | `scripts/sync_bible.py` (standard library only) |
| Local checks | `Makefile`: `make check` runs what CI runs |
| CI | `.github/workflows/pr-check.yml`, `.github/workflows/bible-post-merge.yml` |
