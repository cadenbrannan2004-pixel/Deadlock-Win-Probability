# Architecture

The target design and what exists today. The module inventory in
[BIBLE.md](BIBLE.md#live-status) shows which files are implemented and which are still empty
stubs. Why it is shaped this way: [ADR-003](DECISIONS.md#adr-003-live-safe-shared-core-and-dual-mode-live-companion).

## End to end

Module names are relative to the `soulledger` package (`src/soulledger/`).

```
 Deadlock Data Lake ─────────────┐        Deadlock REST + Live API ───────────────┐
 data.deadlock-api.com           │        api.deadlock-api.com                    │
 (DuckLake, match_player parquet)│        (assets, builds, analytics, live)       │
                                 ▼                                                ▼
                              ingest ──▶ data/raw, data/processed (DuckDB)   api clients
                                 │                                                │
                                 ▼                                                │
                 features (live-safe snapshots at time t) ◀───────────────────────┤
                    │                    │                                        │
                    ▼                    ▼                                        │
       train_win_model           explain (SHAP, threats)                          │
          └──▶ models/                   │                                        │
                    └──────────┬─────────┘                                        │
                               ▼                                                  │
                      recommender (counter items, community builds) ◀─────────────┘
                               │
                               ▼
                     service.app (FastAPI) ◀── service.live (active matches + SSE)
                               │
                               ▼
                    web/ (browser app)  ──▶ optional Tauri/Electron wrapper
```

## External data sources

### Deadlock Data Lake (`data.deadlock-api.com`)

Bulk history for training. A DuckLake catalog (`v1/manifest.json`) over parquet files. The main
table is `match_player`: one row per player per match, 164 columns, including nested arrays
flattened to parallel columns (`items.item_id`, `items.game_time_s`, `stats.*`) that carry the
per-player state over time. Large: always filter on `match_id` or `start_time` so DuckDB can
skip files. `match_player` can hold duplicate rows from incremental export; dedupe on
(`match_id`, `account_id`) by newest `created_at`.

### Deadlock REST and Live API (`api.deadlock-api.com`)

| Endpoint | Used for |
|---|---|
| `/v1/assets/heroes` | Hero ids, names, images |
| `/v1/assets/items` | Item ids, names, slot (Weapon, Vitality, Spirit), cost, tier, effects |
| `/v1/assets/build-tags` | Tags on community builds |
| `/v1/builds` | Community builds, with the in-game Build ID, ability order and item groups |
| `/v1/analytics/hero-build-stats` | Win rates of builds per hero (optional `hero_ids` query parameter) |
| `/v1/analytics/hero-counter-stats` | Hero vs. hero win rates (counters) |
| `/v1/analytics/hero-synergy-stats` | Hero with hero win rates (synergy) |
| `/v1/analytics/item-wpa-stats` | Win Probability Added per item. Marked **Experimental** by the API. |
| `/v1/matches/{match_id}/metadata` | A finished match's full metadata (post-match, M5) |
| `/v1/players/{account_id}/match-history` | A Steam account's recent matches (post-match, M5) |
| `/v1/matches/active` | Automatic discovery: the top ~200 Watch-tab matches, with rosters, team net worth, objectives |
| `/v1/matches/live/urls` | Broadcast URLs for live matches |
| `/v1/matches/demo/live/query` | Server-Sent Events (SSE): SQL over a live broadcast, per-player CS, denies, items, KDA. Takes a `broadcast_url` from `/v1/matches/live/urls` or a `match_id`, in which case the server spectates the lobby itself. |

Live data lags the real game by Valve's ~2–3 minute spectator delay. `/v1/matches/active` is
only the automatic discovery limit: a match outside the top 200 can still be followed by
passing its `match_id` to the live query. The live query is rate-limited: 6 requests per hour
per IP without an API key, or 10 per 10 minutes and 50 per hour with one. Card M1-2 measures
these limits, and whether a non-Watch-tab `match_id` works, before any live feature is built
on them.

## Live-safe feature principle

A feature computed for game time `t` may use only information observable at or before `t`:
the 12 heroes, items bought by `t`, souls, kills, objectives and stats up to `t`. Never the
match result, final stats, or anything later in the match. One function,
`features.snapshot(match_state, t)`, builds the feature row for all three uses:

- **Training and post-match** replay a finished match and take snapshots at many `t`.
- **Live** builds one snapshot from the latest live state.
- **Playground** builds one snapshot from a state the user typed in.

Because training sees exactly the features live play produces, a model that scores well
offline is not quietly using the future. Tests check this: a snapshot at `t` must not change
when events after `t` are added or removed.

`t = 0` is the draft: rosters only. The same model covers the draft through late game.

## Dual-mode live companion

| | 0:00 Instant Matchup Mode | Live Broadcast Mode |
|---|---|---|
| Works for | Any game | Matches found in `/v1/matches/active`, or any match given by `match_id` (pending M1-2) |
| Input | The 12 heroes and your hero, loaded or picked by hand | A `match_id` (picked from the active list or entered), then the SSE stream |
| Delay | None | ~2–3 min spectator delay, shown in the UI |
| Gives | Draft win %, who counters you, best community build, counter-item plan | All of the left, plus the live scoreboard (CS, denies, souls, items), live win % and spike alerts |

`soulledger.service.live` turns both inputs into the same match-state object, so the rest of the
pipeline does not know which mode it is in. The UI labels the data's delay. If the stream
fails or hits its rate limit, the app falls back to Instant Matchup Mode with
the last known state.

## Modules

### Backend (`src/soulledger/`)

| Module | Status | Role |
|---|---|---|
| `config.py` | Implemented | Loads `.env`. Each setting reads `SOULLEDGER_<name>`, then the legacy `DLWIN_<name>`. `DATA_LAKE_URL` (env `SOULLEDGER_DATA_LAKE_URL`, default `https://data.deadlock-api.com`), `MANIFEST_URL`, `DATA_DIR`, `RAW_DIR`, `PROCESSED_DIR` (env `SOULLEDGER_DATA_DIR`, default `data`), `CACHE_DIR` (`data/cache`), `API_BASE_URL` (env `SOULLEDGER_API_URL`, default `https://api.deadlock-api.com`), `API_KEY` (env `SOULLEDGER_API_KEY`, optional). |
| `ingest.py` | Partly implemented | Today: `fetch_manifest()` saves the data lake manifest to `data/raw/manifest.json`; `describe()` prints it (`python -m soulledger.ingest`). Planned (M1): pull `match_player` slices into DuckDB and cache game assets. |
| `api.py` | Implemented (M1-1) | `DeadlockAPIClient`: one `httpx` client for the REST API. `get_json()` caches responses on disk in `CACHE_DIR` (key: base URL, path and the sorted query, including any query string written into the path, never the API key; per-call `ttl_s`, where `None` never expires and `<= 0` skips the cache; JSON `null` is cached too), retries transport errors, 429 and 5xx (honouring `Retry-After`, else exponential backoff, capped by `max_backoff_s`), paces calls with `min_interval_s`, and raises `DeadlockAPIError` / `RateLimitError`. `stream()` opens uncached streaming GETs such as the live SSE query, with no read timeout by default so idle SSE connections stay open. The API key is sent only in the `X-API-KEY` header. Typed endpoint wrappers come in M1-3 and M1-6. |
| `features.py` | Stub (M2) | Live-safe `snapshot(match_state, t)`: roster, matchup and synergy priors, economy, items, objectives. |
| `train_win_model.py` | Stub (M2) | Trains and calibrates the win probability model; writes artifacts to `models/`. |
| `explain.py` | Stub (M2) | SHAP explanations of a prediction and the "Who Counters You" threat ranker. |
| `recommender.py` | Stub (M3) | Counter-item recommender (`+Win%` per candidate item, reason tags) and community build ranker. |
| `service/app.py` | Stub (M4) | FastAPI app: matchup, prediction, threats, items, builds, and post-match endpoints. |
| `service/live.py` | Stub (M4) | Live adapter: polls active matches, reads the SSE stream, keeps the match state current. |

### Frontend (`web/`)

Empty today. Planned in M4: React and TypeScript, talking only to `soulledger.service.app`. Pages
follow the product sections: Live Companion (M4), Post-Match (M5), Playground (M6). The
desktop wrapper (M6) loads the same build and starts the local backend.

### Other folders

| Folder | Role |
|---|---|
| `data/raw/`, `data/processed/`, `data/cache/` | Local data and the API response cache, git-ignored |
| `models/` | Trained model artifacts |
| `notebooks/` | Exploration; nothing here is imported by the package |

## Tooling

| Piece | Where |
|---|---|
| Lint and format | `ruff`, configured in `pyproject.toml` |
| Tests | `pytest`, in `tests/` |
| Bible sync | `scripts/sync_bible.py` (standard library only) |
| Local checks | `Makefile`: `make check` runs what CI runs |
| CI | `.github/workflows/pr-check.yml`, `.github/workflows/bible-post-merge.yml` |
