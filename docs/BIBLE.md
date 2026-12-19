# SoulLedger Bible

The single entry point for this project. Read this first, whether you are a person or an AI agent.
It links to the detailed docs, explains how work moves through the repo, and ends with a live
status section that CI keeps honest.

## Quick links

| Doc | What it holds |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | Data sources, the live-safe core, the live modes, and each module's status |
| [MILESTONES.md](MILESTONES.md) | Milestones and their cards, with the card template |
| [DECISIONS.md](DECISIONS.md) | Architecture Decision Records (ADRs) |
| [CHANGELOG.md](CHANGELOG.md) | What changed, plus the auto-managed log of merged PRs |
| [../AGENTS.md](../AGENTS.md) | Required onboarding for AI agents |

## Project overview and vision

SoulLedger (Python package `soulledger`) is a Deadlock companion: a win probability model, threat ranker and build advisor
built on match data from the [Deadlock API](https://deadlock-api.com). It is a personal project
for the owner's own games, with no deadlines.

### One core, three product sections

Everything runs on one **live-safe core** in Python (`src/soulledger/`: DuckDB, the ML models, a
FastAPI service) behind one browser **web app** (`web/`). Live-safe means a prediction at game
time `t` uses only what was observable at or before `t` (see
[ADR-003](DECISIONS.md#adr-003-live-safe-shared-core-and-dual-mode-live-companion)), so the same
features serve live games, past matches and the sandbox. The web app may later be wrapped into
a desktop executable (Tauri or Electron) without changing the core.

1. **Live In-Game Companion (primary focus, built first).** Open in a browser while playing.
   - **Dual-team live scoreboard** with the stats Deadlock hides in game: Creep Score (CS),
     CS/min, denies, soul difference against your lane opponent, plus KDA, net worth,
     objectives and items for all 12 players. Neutral (jungle) souls are not in the live
     stream, so they are shown only if derived from `CurrencyChangedEvent`
     ([ADR-004](DECISIONS.md#adr-004-live-broadcast-mode-data-contract)).
   - **Win probability** driven by both 6-hero rosters and the live game state and economy.
   - **"Who Counters You" threat panel**: ranks the enemy heroes most dangerous to your hero,
     says why, and alerts on power spikes (a key threat finishes a major item or pulls ahead).
   - **Counter-item and next-item recommender**: the items to buy now against this enemy
     roster and their builds, each with a one-line reason tag (anti-heal, silence or curse,
     spirit or bullet resist), soul cost, slot (Weapon, Vitality, Spirit) and modeled `+Win%`.
   - **Community build recommender**: ranks real community builds (`/v1/builds`,
     `/v1/analytics/hero-build-stats?hero_ids=...`) for your hero against the enemy roster and
     shows the in-game Build ID, a fit score with its rationale, ability order and item path.
   - **Two live modes**, because the API cannot see every game in real time:
     - **0:00 Instant Matchup Mode**: works from hero select with no delay. Load or pick the
       12 heroes and your own; get draft win probability, who counters you, the recommended
       community build and a counter-item plan.
     - **Live Broadcast Mode**: follows a match through the
       `/v1/matches/demo/live/query` SSE stream (per-player CS, denies, items, KDA), given a
       `match_id` or a broadcast URL. `/v1/matches/active` (the top 200 Watch-tab matches:
       rosters, team net worth, objectives) finds matches automatically; other matches need
       their `match_id` (verified to work for matches outside the Watch tab). It lags the
       real game by Valve's spectator delay (measured at about 35 s, at most about 105 s),
       updates every 3 s, and spectating a new `match_id` is rate-limited.
2. **Post-Match Companion.** Look up a match by ID or a Steam account and get the full win
   probability timeline, the biggest turning points (Mid-Boss, Walkers, teamfights),
   per-player Win Probability Added (WPA), an item timing and build review (what you bought
   against what would have helped most), and CS and economy efficiency against your rank
   bracket.
3. **Build Playground and desktop packaging.** A sandbox: pick both rosters, set the game
   minute, soul budget and items, pull or edit community builds, swap items, and watch win
   probability and threats update. Optionally, a Tauri or Electron executable that bundles the
   web app with the local backend.

### First usable version

Section 1 working end to end (Milestone 4): Instant Matchup Mode for any game, Live Broadcast
Mode for games the API can see, in the browser.

### Out of scope

- Reading game memory, screen capture, or anything that touches the game client. All data
  comes from the public Deadlock API.
- Hosted multi-user service: cloud hosting, user accounts, payments. It runs locally, even
  if it is later packaged and shared as a standalone desktop executable (Milestone 6).
- Mobile apps.

## Workflow and agent operating model

This is a personal project: there are no deadlines, only milestones and cards worked in order.
Every change goes through the same pipeline (see [ADR-001](DECISIONS.md#adr-001-multi-agent-orchestration-and-review-pipeline)).

Reuse one Orchestrator chat and exactly three persistent worker chats for all tasks.
Never create a new chat per task.

1. The **Orchestrator** plans and tracks progress, offers three options for major decisions
   and leaves the choice to the owner. It writes no code.
2. The **Builder** implements the card on a branch or worktree, updates the docs and runs
   `make check` until it passes. The owner can switch from Claude Opus 5.5 for a session.
   The Builder must always use a different model from the Code Reviewer.
3. The **Code Reviewer** (Gemini 4 Neon) reviews the branch before any PR opens. The Builder
   fixes findings on the branch.
4. The **PR Reviewer** (Claude Opus 5.5) reviews the opened PR alongside the automated
   **PR Checker** (`.github/workflows/pr-check.yml`), which checks lint, formatting,
   tests, Bible sync and the Bible update gate.
5. **Post-merge sync** (`.github/workflows/bible-post-merge.yml`). Records the merged PR in
   [CHANGELOG.md](CHANGELOG.md), re-syncs this file, and commits to `main` as `github-actions[bot]`.

### Bible rules for every PR

- Update the narrative docs that the change affects: architecture, milestones and cards,
  decisions, changelog.
- Run `make sync-bible` to refresh the live status below, then commit the result.
- The **Bible update gate** fails a PR that changes code (`src/`, `scripts/`, `web/`,
  `pyproject.toml`, `.github/`, `Makefile`) without touching `docs/`. To skip it, add the
  `skip-bible-check` label or tick `[x] Skip Bible update` in the PR body and give a reason.

## Card types and conventions

Every unit of work is a **card** that belongs to a milestone in [MILESTONES.md](MILESTONES.md).

| Type | Use it for |
|---|---|
| `feature` | User-facing capability that spans layers |
| `data` | Ingesting, storing or cleaning match data |
| `ml` | Features, training, evaluation, explanations |
| `api` | The service layer (`soulledger.service`) |
| `ui` | The web front end (`web/`) |
| `infra` | Tooling, CI, packaging, environments |
| `docs` | Documentation only |
| `bug` | A defect in something that already shipped |

- Card IDs are `M<milestone>-<n>`, for example `M1-3`. IDs are never reused.
- A card is done when its checkbox is ticked in MILESTONES.md, in the same PR that finishes it.
- A PR names the card(s) it works on in its description.

## Live status

Everything between the markers below is generated by `scripts/sync_bible.py`. Do not edit it by
hand. CI fails if it is stale.

<!-- AUTO-SYNC:START -->
<!-- Generated by scripts/sync_bible.py. Do not edit by hand: run `make sync-bible`. -->

### Module inventory (`src/soulledger/`)

| Module | Lines | Status |
| --- | ---: | --- |
| `src/soulledger/__init__.py` | 0 | stub |
| `src/soulledger/analytics.py` | 223 | implemented |
| `src/soulledger/api.py` | 273 | implemented |
| `src/soulledger/assets.py` | 130 | implemented |
| `src/soulledger/baseline.py` | 220 | implemented |
| `src/soulledger/config.py` | 16 | implemented |
| `src/soulledger/dataset.py` | 212 | implemented |
| `src/soulledger/explain.py` | 184 | implemented |
| `src/soulledger/features.py` | 202 | implemented |
| `src/soulledger/ingest.py` | 174 | implemented |
| `src/soulledger/recommender.py` | 0 | stub |
| `src/soulledger/service/__init__.py` | 0 | stub |
| `src/soulledger/service/app.py` | 57 | implemented |
| `src/soulledger/service/live.py` | 0 | stub |
| `src/soulledger/spikes.py` | 149 | implemented |
| `src/soulledger/threats.py` | 147 | implemented |
| `src/soulledger/timeline.py` | 179 | implemented |
| `src/soulledger/train_win_model.py` | 253 | implemented |

18 modules: 14 implemented, 4 stub. Lines are non-empty lines.

### Test inventory (`tests/`)

| Test file | Tests |
| --- | ---: |
| `tests/test_analytics.py` | 8 |
| `tests/test_api.py` | 29 |
| `tests/test_assets.py` | 9 |
| `tests/test_baseline.py` | 7 |
| `tests/test_config.py` | 4 |
| `tests/test_dataset.py` | 10 |
| `tests/test_explain.py` | 12 |
| `tests/test_features.py` | 10 |
| `tests/test_ingest.py` | 10 |
| `tests/test_probe_live_api.py` | 13 |
| `tests/test_service.py` | 9 |
| `tests/test_snapshot_assets.py` | 1 |
| `tests/test_spikes.py` | 17 |
| `tests/test_sync_bible.py` | 24 |
| `tests/test_threats.py` | 12 |
| `tests/test_timeline.py` | 14 |
| `tests/test_train_win_model.py` | 6 |

195 tests in 17 files.

### Milestone progress (`docs/MILESTONES.md`)

| Milestone | Cards done | Status |
| --- | ---: | --- |
| Milestone 0: Project Foundation & Living Bible | 7/7 | complete |
| Milestone 1: Data Layer, Game Assets & Deadlock API Clients | 7/7 | complete |
| Milestone 2: Win Probability, Threat & Explainability Engine | 8/8 | complete |
| Milestone 3: Counter-Item & Community Build Recommender | 0/4 | planned |
| Milestone 4: Section 1 MVP — Live In-Game Companion Web App | 2/12 | in progress |
| Milestone 5: Section 2 — Post-Match Companion | 0/6 | planned |
| Milestone 6: Section 3 — Build Playground & Desktop Packaging | 0/5 | planned |

24/49 cards complete across 7 milestones.

### Architecture decisions (`docs/DECISIONS.md`)

| ADR | Title | Status |
| --- | --- | --- |
| ADR-001 | Multi-Agent Orchestration and Review Pipeline | Accepted |
| ADR-002 | Automated Living Bible and CI Sync | Accepted |
| ADR-003 | Live-Safe Shared Core and Dual-Mode Live Companion | Accepted |
| ADR-004 | Live Broadcast Mode Data Contract | Accepted |
| ADR-005 | Base UI for frontend primitives and fixed agent chats | Accepted |
| ADR-006 | Web stack | Accepted |
| ADR-007 | LightGBM for snapshot win probability | Accepted |
| ADR-008 | One live win model from draft onward | Accepted |
| ADR-009 | Whole-match counters for threat ranking | Accepted |
| ADR-010 | One current threat list with persistent counter tags | Accepted |
| ADR-011 | Power spikes for the top threat and every counter | Accepted |

11 ADRs recorded.
<!-- AUTO-SYNC:END -->
