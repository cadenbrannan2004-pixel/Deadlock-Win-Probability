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
       train_win_model           explain (SHAP), threats → spikes                 │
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

The [public dumps](https://deadlock-api.com/data-dumps) publish a DuckLake catalog
and a [file manifest](https://data.deadlock-api.com/v1/manifest.json). Run
`python -m soulledger.ingest` for the manifest summary or append `--days N` to load
the last N × 86,400 seconds through the inclusive `match_player.watermark_hi` (UTC).
This is an export cutoff. Matches can still arrive late.

Base files are partitioned by match ID. Use their inclusive `min_start_time` and
`max_start_time` to skip unrelated files. Residual and delta files can mix partitions.
Their `lo` and `hi` bound `created_at`. A match must have started by creation, so
`hi` can rule out old files, while `lo` cannot rule out late reports. DuckDB reads
the remaining Parquet URLs with projection and an exact half-open `start_time` filter.
Ingest refuses a window that would select every remote file.

The CLI defaults to `game_mode = 'Normal'` in `data/processed/matches-normal.duckdb`.
StreetBrawl has different rules and accounted for 19.4% of player rows in a one-day
sample (manifest 2352). Mixing those games into training or CS benchmarks would skew
the results. Use `--all-modes` for the separate `data/processed/matches.duckdb` export.
Keep one mode selection per database when calling `ingest()` directly.

Each file commits its rows and the covered interval in `loaded_files` together.
If the stored column list differs from the projection, delete the affected database
and reload it so every file supplies the same timeline fields.
The URL identifies an immutable export file. A repeat
skips covered intervals. A wider window can revisit partially loaded files. Ingest
retains earlier history. The `match_player` unique key is (`match_id`, `account_id`).
A window function picks the newest `created_at` within each file and only newer versions
replace stored rows. Quote dotted names in SQL, for example `"items.item_id"`.

| Purpose | Retained columns |
|---|---|
| Match and export | `match_id`, `start_time`, `created_at`, `duration_s`, `game_mode`, `match_mode`, `game_mode_version`, `winning_team`, `match_outcome` |
| Roster and context | `account_id`, `team`, `player_slot`, `hero_id`, `assigned_lane`, `average_badge_team0`, `average_badge_team1`, `abandon_match_time_s` |
| Item arrays | `items.item_id`, `items.game_time_s`, `items.sold_time_s`, `items.flags`, `items.imbued_ability_id` |
| Death events | `death_details.game_time_s`, `death_details.killer_player_slot` |
| Creep stat arrays | `stats.neutral_kills`, `stats.gold_lane_creep`, `stats.gold_neutral_creep` |
| Stat arrays | `stats.time_stamp_s`, `stats.net_worth`, `stats.kills`, `stats.deaths`, `stats.assists`, `stats.creep_kills`, `stats.denies`, `stats.level`, `stats.player_damage`, `stats.boss_damage` |
| Objective arrays | `objectives.destroyed_time_s`, `objectives.team_objective`, `objectives.team`, `mid_boss.destroyed_time_s`, `mid_boss.team_killed`, `mid_boss.team_claimed` |

Use death events for exact kill and death times between periodic stat samples.
Keep labels and final-match fields out of live features. Reconstruct state only from
events and stat samples observable by the prediction time (ADR-003).

### Deadlock REST and Live API (`https://api.deadlock-api.com`)

Use `assets.load_assets(client)` with a `DeadlockAPIClient`. The first load fetches any
missing responses. By default, subsequent loads reuse valid cached data indefinitely.
Pass a positive `ttl_s` when online to refresh entries older than that many seconds.
The loader supplies a parser to `get_json` for each asset table. It checks the
response shape and field types on cache hits and before each atomic cache write.
An invalid cache entry triggers a fetch even if it's fresh. Other JSON callers
still receive raw data by default.
Each table supports integer lookup (`assets.heroes.by_id[1]`) and case-insensitive
display names (`assets.items.by_name("silencer")`). Unknown keys raise `KeyError`.
Each table's `values()` returns all rows sorted by name. Roster pickers should filter
on `hero.selectable`. Heroes in development remain selectable if the API allows player
selection and the hero is not disabled.

The items endpoint also contains abilities and hero weapons. The items table keeps all
`upgrade` rows with their original unsigned live `vecUpgrades` ids, including 77 legacy
rows with `shopable=False` in the verified response. M3-1 and M3-2 must filter on
`item.shopable` before recommending purchases.
Tier 5 costs of 9999 are API placeholders. M2 and M3 must handle them separately in cost sums and comparisons.
When names collide, prefer a shop item and retain both ids. Hero portraits and small
icons are separate. Item images prefer shop art and fall back to the generic image.
Missing artwork yields `None`. Build tags use the API's `label` as their display name.

| Endpoint | Used for |
|---|---|
| `/v1/assets/heroes` | Hero ids, names, images |
| `/v1/assets/items` | Item ids, names, slot (Weapon, Vitality, Spirit), cost, tier, shop availability and images |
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
| `/v1/matches/demo/schema` | The entity and event tables, with columns and types, that demo and live queries can select from |
| `/v1/matches/demo/live/query` | Server-Sent Events (SSE): SQL over a live broadcast, per-player CS, denies, items, KDA. Takes a `broadcast_url` from `/v1/matches/live/urls` or a `match_id`, in which case the server spectates the lobby itself. |

`/v1/matches/active` is only the automatic discovery limit: a match outside the Watch tab can
still be followed by passing its `match_id` to the live query, which M1-2 verified. Measured
delay, cadence, fields and rate limits are in [Live API and SSE findings](#live-api-and-sse-findings-m1-2);
the resulting rules for Live Broadcast Mode are [ADR-004](DECISIONS.md#adr-004-live-broadcast-mode-data-contract).

### Analytics and community builds (M1-6)

`soulledger.analytics` returns frozen dataclasses. All five functions use the supplied
`DeadlockAPIClient` disk cache. The default TTL is one hour. Use `ttl_s=None` to retain
an exact query indefinitely or `ttl_s=0` to bypass the cache. The following behavior
was checked against the [OpenAPI specification](https://api.deadlock-api.com/openapi.json)
and live responses on 2026-12-17. Trimmed recordings are in `tests/fixtures/`.

- **Window and rank.** The four stats functions take `Filters`. The default starts at
  midnight UTC 14 days before today and runs through now. This keeps cache keys stable
  within a day and limits patch drift, but can span a balance update. Pass explicit
  `min_unix_timestamp` and `max_unix_timestamp` in seconds for a fixed patch window.
  With only a maximum the lookback anchors to that date. For training, use only prior
  periods fully closed before the target match, accounting for endpoint rounding.
  All ranks are included by default. `min_average_badge` and `max_average_badge` bound
  both teams' average ranks (tier followed by subtier, API range 0–116).
- **Roster priors.** `hero_counter_stats`, `hero_synergy_stats` and `hero_build_stats`
  default to `game_mode="normal"` as in M1-4 and `min_matches=20`. Use the counts to
  assess uncertainty. Both pair endpoints default to same-lane pairs upstream. We send
  `same_lane_filter=False` for whole rosters. Counter wins belong to `hero_id` against
  `enemy_hero_id`. Synergy wins belong to the unordered pair `hero_id1`, `hero_id2`.
- **Experimental item WPA.** `item_wpa_stats` returns percentage points, interval bounds,
  grade and purchase counts. Only Normal games contribute upstream. Use `min_purchases`
  (default 20). Optional `hero_ids` pool purchases across those heroes. Badge filters
  use whole tiers and exclude unranked matches. Dates cover whole UTC days including
  the end date, up to 62 days. HTTP 404/410 returns `None` so callers can omit this
  signal if the route disappears. An empty list means no results. Other errors propagate.
- **Build performance.** `hero_build_stats(client, hero_ids=[1, 2])` sends a single
  comma-separated list. The API rounds times to hours and limits multi-hero queries
  to 31 days. Stats describe the build selected at match start, even if the player
  switched later. Join on `hero_id` and the in-game `hero_build_id`.
- **Build catalog.** `builds` takes singular `hero_id` or `build_id` and pages with
  `start` and `limit`. It requests latest versions by weekly favorites. Both weekly and
  total favorites can be null. Author is an account ID. Catalog timestamps refer to
  build edits or publication, so match filters do not apply. Ability order preserves
  repeated IDs in `ability_order.currency_changes`. The item path preserves ordered
  `mod_categories`, including optional groups. Their `mods[].ability_id` values are
  item IDs. These are recommendations, not a record of actual purchases.

## Live API and SSE findings (M1-2)

Measured on 2026-12-17 from five live captures by `scripts/probe_live_api.py` (no API key
configured, so every number below is unauthenticated). Raw captures are in `data/raw/`
(git-ignored). Re-run the script to refresh them.

### Discovery endpoints

| Endpoint | Observed |
|---|---|
| `/v1/matches/active` | 150 matches (the docs say up to 200), all started in roughly the last 5 to 60 minutes. Each has `match_id`, `start_time`, 12 players (`account_id`, `team`, `hero_id`), team `net_worth`, `objectives_mask_team0/1`, `match_mode`, `spectators`. No per-player stats. Cached by Cloudflare: `cache-control: public, max-age=120, stale-while-revalidate=120`, so it can be up to about 4 minutes stale. |
| `/v1/matches/live/urls` | 42 to 44 entries of `match_id`, `broadcast_url`, `lobby_id`, `updated_at`. Only 5 to 13 were also in `/active`: the list holds every match someone spectated in the last hour, including matches outside the Watch tab. Same 120 s cache. A match spectated by `match_id` appears here afterwards. |
| `/v1/matches/demo/schema` | 1001 tables (934 entity, 67 event) with columns and Arrow types. `cache-control: max-age=86400`. |

No `ratelimit-*` or `x-ratelimit-*` header was returned on any `200` response, for these
endpoints or the SSE stream. Rate-limit headers appear only on `429`.

### Query language and stream format

- The SQL engine is Apache DataFusion. Column names are case sensitive: mixed-case names must
  be double-quoted (`"m_iTeamNum"`), or the stream returns an `error` event naming the column.
- An invalid query still gets HTTP `200`; the failure is an `event: error` with
  `{"status": 400, "error": "..."}`, then `event: end`.
- Event types: `message` (one result row as JSON; `null` columns are left out), `status`
  (`{"message": "Broadcast relay not ready yet (attempt N ...), retrying..."}` while a freshly
  spectated relay starts), `error`, `end`. The server also sends `: ping` comment lines.
- Entity tables emit one row per entity per tick, changed or not. `CCitadelPlayerController`
  gave 14 rows per tick (12 heroes, plus 2 spectator controllers with `hero_id` 0 and
  `team` 1), about 900 rows per second. A 180 s capture of the query below was 104 MB of JSON.
- A server-side filter `WHERE tick % 64 = 0` returned no rows at all, so downsample on the client.
- Event tables emit one row per event.

### Fields verified in the live stream

From `CCitadelPlayerController` (prefix `m_PlayerDataGlobal__m_`), present on 100% of hero rows:

| Need | Column | Live? |
|---|---|---|
| Creep Score (CS) | `iLastHits` | Yes, increments in real time |
| Denies | `iDenies` | Yes |
| Net worth (souls) | `iGoldNetWorth`; unspent souls `iGold` | Yes |
| KDA | `iPlayerKills`, `iDeaths`, `iPlayerAssists` | Yes |
| Level, damage | `iLevel`, `iHeroDamage`, `iObjectiveDamage`, `bAlive` | Yes |
| Hero, team, player | `nHeroID`, `m_iTeamNum` (2 and 3), `m_steamID` (SteamID64) | Yes |
| Current items | `vecUpgrades`: a list of 8-byte hex strings; the first 4 bytes, little-endian, are the item id from `/v1/assets/items` (103 of 103 decoded to shop items) | Yes |
| Soul breakdown | `iCreepGold`, `iCreepGoldNeutral` (neutral or jungle souls), `iCreepGoldDeny`, and the other `iCreepGold*` columns | **No: always 0 in every live capture** |

Event tables that streamed rows live: `ItemPurchaseNotificationEvent` (`userid`, `ability_id`
= item id, `sell`, `quickbuy`), `HeroKilledEvent` (pawn entity indexes, assisters,
`killfeed_gold`), `BossKilledEvent` (`objective_team`, `entity_killed_class`, `gametime`,
`bosses_remaining`), and `CurrencyChangedEvent` (`userid`, `currency_type`,
`currency_source`, `delta`, `new_value`). `ItemAcquiredEvent` and `ObjectiveMaskEvent` gave no
rows in two to three minutes of mid-game play. Game clock state comes from
`CCitadelGameRulesProxy`: `m_pGameRules__m_flGameStartTime`, `m_nTotalPausedTicks`,
`m_bGamePaused` and `m_iMidbossKillCount`.

### Timing

- **Tick rate: 64.** `BossKilledEvent.gametime` equals `tick / 64` exactly. The in-game clock
  is `(tick - m_nTotalPausedTicks) / 64 - m_flGameStartTime`. `m_flGameStartTime` was 59 to
  71 s, which is the pre-game time on the server clock.
- **Cadence: one fragment every 3.0 s.** The broadcast arrives as 192-tick (3.0 s) fragments,
  median 2.99 s apart. Each fragment lands in a 20 to 60 ms burst (192 ticks × 14 rows = 2688
  rows). Events arrive in the same fragments.
- **Backlog on connect:** the first burst carries the last 1728 ticks (27 s) at once. There is
  no earlier history: the stream starts near the live edge, not at the start of the match.
- **Time to first row:** about 1 s through a `broadcast_url` or for a match spectated in the
  last hour. A fresh `match_id` spectate took 55 to 58 s, sending 21 to 25 `status` events
  first.
- **Spectator delay:** at the newest tick, wall time minus (`start_time` + `tick / 64`) was
  33.9 s and 35.6 s in two steady-state captures, and 54.7 s right after a fresh spectate.
  This assumes `/active`'s `start_time` is server time 0. If it is the in-game 0:00 instead,
  add `m_flGameStartTime` (about 60 s), for 95 to 105 s. Either way the delay is well under the
  2 to 3 minutes assumed before M1-2. Confirm it against the in-game clock during the M4-12
  manual test.
- **Stream lifetime:** streams ran their full 75 to 180 s in four captures. In one capture the
  server closed all four streams at once after 121 s (`incomplete chunked read`), so clients
  must reconnect. With more than three concurrent streams, the fourth and fifth opened only
  after about 15 s.

### Spectating by `match_id`

| Case | Result |
|---|---|
| Watch-tab match (in `/active`, not in `/live/urls`) | First request: HTTP `504` after 8 s. The next three queries got `200`, 21 `status` events, then rows after 57 s. Afterwards the match was listed in `/live/urls`. |
| Match in `/live/urls`, not in `/active` | Rows after 0.8 s (already spectated, so cached). It was newer than every `/active` id, so its absence there may be the 120 s cache, not the Watch tab. |
| **Match in neither list** (id 155779284, inside the `/active` id range but not in it) | `200`, 25 `status` events, then rows after 57.6 s: a real 12-player match at game time 17:20. **A non-Watch-tab match works by `match_id`.** |
| Finished or invalid match (`/v1/matches/{id}/live/url`) | HTTP `500` `{"error": "... Failed to spectate match: \"k_eNotInGame\""}` in 3 s. |

Not tested: a private lobby, and how far below the Watch tab's rank range spectating still
works. The test match was simply a live match the Watch tab did not list.

### Rate limits observed (no API key)

- After three `match_id` captures and one `/live/url` call within about six minutes, the next
  spectate returned HTTP `429` with body
  `{"status":429,"error":{"type":"IP","quota":{"limit":6,"period":3600},"requests":6,"remaining":0,"next_request_in":3273}}`
  and headers `ratelimit-limit: 6`, `ratelimit-period: 3600`, `ratelimit-remaining: 0`,
  `ratelimit-reset: 3273`, `retry-after: 3273`. `/v1/matches/{id}/live/url` and the live query
  share this bucket. Further `429`s raised `requests` but did not push back the reset.
- On the live query, the `429` is a plain HTTP response before any SSE event, so
  `DeadlockAPIClient.stream()` raises `RateLimitError` with `retry_after` set.
- While the bucket was empty, a `match_id` spectated in the last hour still streamed
  (`200`), as documented: cached spectates are free.
- A `broadcast_url` never counts against the spectate limit.
- Not hit, as documented by OpenAPI: 20 live queries per minute per IP, 16 concurrent
  streams per client (the 17th ends the oldest with a `409` error event), and a server-wide
  `429`. With an API key (not tested): spectating is 10 per 10 minutes and 50 per hour per key.

## Live-safe feature principle

A feature computed for game time `t` may use only information observable at or before `t`:
the 12 heroes, items bought by `t`, souls, kills, objectives and stats up to `t`. Never the
match result, final stats, or anything later in the match. One function,
`features.snapshot(match_state, t, priors)`, builds the feature row for all three uses:

- **Training and post-match** replay a finished match and take snapshots at many `t`.
- **Live** builds one snapshot from the latest live state.
- **Playground** builds one snapshot from a state the user typed in.

Because training sees exactly the features live play produces, a model that scores well
offline is not quietly using the future. Tests check this: a snapshot at `t` must not change
when events after `t` are added or removed.

`t = 0` is the draft: rosters only. The same model covers the draft through late game.

### Per-match timeline (M1-5)

Call `timeline.load_match(db, match_id, item_ids=assets.items.by_id.keys())` with an
open M1-4 DuckDB connection and the M1-3 catalog. The returned `Timeline` works after
the connection closes. For in-memory rows use `Timeline(rows, item_ids=...)`. Both
require one complete match with twelve distinct player slots and six players on each
team. Only the loader uses DuckDB. The live adapter can construct the same immutable
dataclasses directly.

`state_at(t)` takes non-negative game seconds and returns a `MatchState` with match ID,
Unix start time, elapsed game seconds, slot-ordered players and teams in Team0, Team1 order. Snapshots can be requested
in any order. They exclude the final result, duration, future sale times and future
samples (ADR-003).

- `PlayerState` holds hero ID, team, slot, inventory IDs, kills, deaths and optional
  `Stats`. Inventory includes purchases through `t` and removes sales at `t`. A zero
  sale time means unsold. The export mixes ability ranks with purchases. Use the
  full upgrade catalog, including legacy IDs, to filter those ranks out.
- Each death event counts for its victim and credits its killer by player slot.
  Slot zero and self-kills give no kill credit. Sampled kill and death totals can
  disagree with the event log and never override it.
- `Stats` records the latest sample time at or before `t`, net worth, creep kills
  (CS), denies, neutral kills, level and assists. The `death_details` arrays have no
  assister column, so assists update only at periodic samples. Kills and deaths use
  exact event times. Never interpolate between samples. Before the first
  sample, stats are unknown (`None`). Neutral kills stay in the replay only.
- `TeamState` sums all six net worths, returning `None` until all six have samples.
  Its ordered `destroyed` events use the match-wide arrays once. Structures belong to
  the defending team, so the opponent gets credit. Destruction time zero means still
  standing. Mid Boss credit uses `team_killed` at destruction. The export has no
  separate claim timestamp. The Mid Boss event carries `team_claimed` as `claimed_by`
  for replay. Live-safe features ignore this field.

### Snapshot features (M2-1)

Build reference data once with `features.build_priors(client, state.start_time, assets)`.
Use a catalog appropriate to the match patch. Pass the result to
`features.snapshot(timeline.state_at(t), t, priors)`. The snapshot performs no I/O.
The timeline accepts Unix seconds or timezone-aware datetimes for match start.
Snapshots require matching game times and reject future stat samples and objectives.
The result is an
ordered dictionary of 65 fixed columns plus one per selectable hero (109 with 44 heroes). Team indices are 0 and 1.
Every difference subtracts Team1 from Team0.

| Count | Features |
|---|---|
| 1 | `time_s` in game seconds |
| 44 | `hero_<id>` in ascending selectable hero ID order. +1 for Team0, −1 for Team1, 0 when absent. Pin the catalog across splits and serving. |
| 3 | `counter_rate` and one `synergy_rate` per team |
| 13 | Twelve `sample_age_s` values in roster order and `at_sample`, 1 only when all twelve samples are at `t` |
| 3 | `team0_net_worth`, `team1_net_worth` and `net_worth_diff` |
| 21 | Each team's CS, denies, level, assists, kills, deaths and `kd` (kills minus deaths), plus seven differences |
| 12 | Each team's guardians, walkers, barracks, shrines, titans and Mid Boss counts through `t` |
| 12 | Each team's held item counts for tiers 1–5 and `item_souls`. Count tier 5 items but exclude their 9999 placeholder from souls. |

Kills and deaths use exact events. Sample age is `t − sampled_at`. Stats such as
assists are carried forward until the next sample. Missing samples yield `None` for
their ages and affected team totals and differences. This includes draft, when
observed event counts start at zero.

**Live input audit (M2-8).** The controller supplies heroes, teams, KDA, CS,
denies, level, net worth and inventory. The catalog supplies item tiers and costs.
M4-3 will derive sample age and freshness from the game clock and the latest
observation. Leave sampled stats and team net worth unknown before 3:00 to match
training. Pre-match rates come from analytics. Neutral kills have no verified
live counter and are excluded (ADR-008).

Objective masks and `BossKilledEvent` cover structures, with gaps on late joins
outside the Watch tab or across reconnects. The stream has about 27 seconds of
history. The verified `m_iMidbossKillCount` gives a total. M1-2 did not establish
a reliable way to recover each team's earlier Mid Boss kills from that total or
verify team attribution for every Mid Boss event. M4-3 needs to verify this before
using those counts live. Both Mid Boss inputs remain in the model.

**Prior cutoff.** The helper uses the 14 complete UTC days before the supplied cutoff's
date. Both M1-6 requests use the same inclusive last Unix second, Normal games, all
lanes and at least 20 matches. Cache the two responses on disk indefinitely and reuse
the computed rates by API base URL, resolved cache directory and UTC day. The snapshot rejects any window ending
at or after the match start, even for late-game snapshots. Counter rates average
available Team0-versus-Team1 pairs (up to 36). Synergy averages available unordered
pairs per team (up to 15). Each pair contributes its own wins divided by games with
equal weight. No observations yields `None`.

**Objective leakage.** `CREDIT_MID_BOSS_CLAIM_AT_KILL` defaults to false. Credit
the killing team at destruction, the event available live. The Rejuvenator can remain
contested for 6–15 seconds or longer. The claimant differed from the killer in 9.3%
of reviewed rows. Crediting the claimant at kill time would reveal a later outcome.
Core destruction was observed only in the final second or at match end, so it stays
in the replay and is excluded from the feature vector as an outcome proxy.

### Training dataset (M2-2)

Run `python -m soulledger.dataset` after Normal ingest. The builder selects matches
with 12 distinct slots, six players per team, consistent start time, duration over
60 seconds and a single known winner. To reduce bias toward
short games near export time, require starts at least 90 minutes before the latest
loaded watermark (`max(loaded_files.hi) - 1`, since ingest stores exclusive bounds).
This buffer assumes games finish within 90 minutes. Optional `--limit N` takes the newest N
eligible matches, breaking ties by descending match ID. Alternatively, `--sample N`
takes up to N matches across all eligible history. Divide the newest-first list
into N equal intervals by rank and take each midpoint rounded down (zero-based).
This samples in proportion to match volume, before splitting or generating any
rows. Each selected match keeps every eligible minute. The sidecar reports
`available_matches` before either cap. DuckDB sorts replay rows
in batches of up to 4,096 matches. The builder writes compressed
Parquet chunks of up to 8,192 snapshots, named with zero-padded row counts so they
sort in order, and combines them with DuckDB. Replays fetch `start_time` as Unix
seconds, because DuckDB 2 needs `pytz` to return `TIMESTAMPTZ` to Python.

Use one asset catalog per run and M2-1 priors keyed to each match's UTC start day.
`snapshot()` rejects roster heroes outside the catalog, which serving relies on. The
builder instead skips such matches and counts them as `skipped_unknown_heroes` in the
sidecar. The JSON sidecar stores the
ordered `hero_ids` so serving can reproduce the same columns.
Snapshot at draft and every 60 seconds while `t < duration_s - 60`. This drops the
entire last minute, including the final sample at match end. The minute grid
captures events between samples. Sample ages and `at_sample` tell the model how
fresh the carried-forward stats are. The replay query omits the winner and duration.

Each row contains `match_id`, `t`, the M2-1 vector (currently 109 features),
`team0_won` and `split`. Train only on the vector. Its `time_s` already encodes
`t`. Only the label uses `winning_team`. Split by match start time, aiming for
80% train, 10% validation (`valid`) and 10% test, newest last. Equal starts stay
together. Fewer than three distinct starts yields training data only. The adjacent
JSON records inclusive validation and test boundaries in Unix seconds (null for
training-only runs), match counts by split and total snapshot rows. Long matches contribute more rows, and
row order is not guaranteed (see M2-4).

### Draft-only baseline (M2-3)

`python -m soulledger.baseline [dataset.parquet]` (default `data/processed/training.parquet`)
trains the benchmark every later model must beat. It reads only the `t = 0` row of each
match: the signed hero indicators for the sidecar's pinned `hero_ids` plus the pre-match
`counter_rate` and both `synergy_rate`s (a missing pair rate counts as 0.5). Any other
feature is rejected when fitting and when loading. Features are standardized and fitted
with L2 logistic regression by Newton's method in NumPy. ADR-007 covers the main model.
The penalty is tuned by `valid` log loss for two candidates: the full draft model and a prior-only model on the three
rates. Whichever has the lower `valid` log loss is refit on `train` plus `valid` and
saved. `test` is scored once for both candidates and the Team0 base rate. At `t = 0`
there is one row per match, so the metrics are per match.

Output goes to `models/draft_baseline.json` (git-ignored): hero IDs, feature names,
standardization, coefficients and penalty, as plain JSON instead of a pickle.
`DraftModel.load().predict(vector)` scores any M2-1 vector and ignores its game-state keys.
Its sigmoid is stable for extreme scores, and AUC is `null` when the split has one class.
`draft_baseline.metrics.json` holds log loss, Brier score, AUC and a 10-bin calibration
table for each model.

First run (2026-12-17): the 10,000 newest eligible matches (`--limit 10000`, 360,340
snapshot rows; 8,000 train, 1,000 valid and 1,000 test matches). Valid log loss chose the
**prior-only** model (0.6607 against 0.6618), so that is the saved baseline.

| Test split (1,000 matches) | Log loss | Brier | AUC |
|---|---|---|---|
| Draft (heroes + pair rates, L2 0.1) | 0.6647 | 0.2360 | 0.640 |
| **Prior-only (three pair rates, L2 30), saved** | 0.6592 | 0.2335 | 0.650 |
| Base rate | 0.6934 | 0.2501 | 0.500 |

The 44 hero indicators are collinear with the pair rates, which come from millions of
matches, and add noise with 8,000 training matches. The draft model's calibration bins agree within about 0.09 of
their observed rates where they hold at least 40 matches.

### Calibrated win model (M2-4)

`python -m soulledger.train_win_model` fits one LightGBM binary classifier across all
minutes (ADR-007 and ADR-008). It selects the 109 M2-1 features by name. Only `time_s` encodes
elapsed time. Missing inputs become NaN. The trainer checks that each match has one
split, one label and one draft. Neither training nor evaluation depends on Parquet
row order.

`WinModel.load().predict(vector)` returns the calibrated Team0 probability.
The git-ignored `models/win_model.json` contains the native booster text with the
ordered feature names, pinned `hero_ids`, and the intercept and slope for
`sigmoid(intercept + slope * raw_score)`. Prediction rejects a different catalog.
The adjacent `win_model.metrics.json` holds validation and test scores plus the
phase bins used by `scripts/plot_calibration.py`.

**Protocol.** Alternate sorted validation match IDs between selection and calibration.
For each weighting scheme, stop after 20 rounds without improvement in selection
log loss, up to 1,000 trees since M2-8. Choose the lowest per-row selection log loss because the
live forecast updates throughout play. Fit the Platt sigmoid once on the remaining
validation matches. The test split plays no role in these choices.

**Full-day results** (2026-12-18). The local Normal export yielded 116,510 matches
and 4,229,061 snapshots. Starts run from December 16 at 17:24 UTC through December
17 at 15:53 UTC. This measures a later window of the same day of data. Performance
on future patches is unknown.

| Chronological split | Matches | Rows |
|---|---:|---:|
| Train | 93,207 | 3,388,541 |
| Valid, selection | 5,826 | 210,155 |
| Valid, calibration | 5,826 | 210,415 |
| Test | 11,651 | 419,950 |

For equal-match training, each row gets weight proportional to `1 / rows_per_match`,
normalized to mean one. The weighted scores give each match total weight one.
Weighted AUC compares positive and negative rows using the product of their weights,
with half credit for ties.

| Training weights | Best trees | Selection log loss per row | Selection log loss per match |
|---|---:|---:|---:|
| Uniform | 293 | 0.54431 | 0.52381 |
| Equal match | 298 | 0.54398 | 0.52203 |

Equal-match training won narrowly on the primary measure and also improved
equal-match log loss. Both best iterations were close to the 300-tree cap.
The PR #14 model used 298 trees and per-row Platt calibration (intercept −0.02877,
slope 0.96528).

The trainer reruns M2-3 on the same chronological splits, selecting on validation
and refitting on train plus valid. The draft prediction stays constant for the
whole game. At draft there is one row per game, so both weightings coincide.

The refit selected the hero and pair-rate model (L2 0.01). LightGBM improved all
three metrics over the full timeline under either weighting. At draft the refit
won on all three metrics. The owner confirmed one LightGBM model from draft
onward to avoid switching predictors at minute one (ADR-008).

| Test sample | Model | Log loss | Brier | AUC |
|---|---|---:|---:|---:|
| Draft | LightGBM | 0.66425 | 0.23591 | 0.63548 |
| Draft | M2-3 refit | 0.66256 | 0.23516 | 0.63848 |
| All rows | LightGBM | 0.54063 | 0.18362 | 0.79650 |
| All rows | M2-3 refit | 0.66621 | 0.23688 | 0.63056 |
| Equal match | LightGBM | 0.51888 | 0.17503 | 0.81559 |
| Equal match | M2-3 refit | 0.66256 | 0.23516 | 0.63848 |

### Multi-day retrain (M2-8)

Manifest 2374 ended at 2026-12-18 14:24 UTC. The guarded seven-day ingest selected
165 of 2,607 files (51.44 GB before column projection) into a fresh Normal database.
Of 1,380,960 distinct match IDs, 1,368,677 were eligible after roster, label,
duration and export-buffer checks. All had known heroes. Running
`python -m soulledger.dataset --sample 116510` kept the previous run's match
budget across the week, yielding 4,233,036 rows. The dataset build and trainer
peaked at 2.84 and 2.54 GB respectively on the 8 GB Mac.

| Match start date (UTC) | Eligible | Train | Valid | Test |
|---|---:|---:|---:|---:|
| Dec 11 (from 14:24) | 104,918 | 8,931 | 0 | 0 |
| Dec 12 | 243,789 | 20,753 | 0 | 0 |
| Dec 13 | 242,699 | 20,660 | 0 | 0 |
| Dec 14 | 202,860 | 17,269 | 0 | 0 |
| Dec 15 | 193,096 | 16,437 | 0 | 0 |
| Dec 16 | 177,442 | 9,158 | 5,947 | 0 |
| Dec 17 | 148,203 | 0 | 5,704 | 6,912 |
| Dec 18 (through 12:54) | 55,670 | 0 | 0 | 4,739 |
| Total | 1,368,677 | 93,208 | 11,651 | 11,651 |

Validation began Dec 16 at 15:34:18 UTC and test began Dec 17 at 09:42:13 UTC.
Training used 3,386,109 rows. Selection used 5,826 validation matches (212,948
rows) and calibration used the other 5,825 (211,583 rows). Both candidates stopped
early under the 1,000-tree cap.

| Training weights | Trees | Selection log loss per row | Per match |
|---|---:|---:|---:|
| Uniform | 218 | 0.54559 | 0.52527 |
| Equal match | 348 | 0.54498 | 0.52252 |

Equal-match weighting won on validation. The Platt intercept was −0.00075 and
slope 0.92071. M2-3 selected heroes and pair rates with L2 10.

**Learning curve.** A separate review measured log loss on validation data only.

| Training matches (approx.) | Validation log loss |
|---:|---:|
| 23,300 | 0.54841 |
| 46,600 | 0.54546 |
| 69,900 | 0.54358 |
| 93,200 | 0.54256 |

The curve has not flattened. Adding the last 23,300 training matches reduced
validation log loss by 0.00102. Extrapolating from this curve, doubling the
sample might reduce log loss by another 0.0015–0.0020 and raise peak training
memory to about 5 GB. Both figures are estimates. M5-2 will revisit sample size
at the next retrain.

**Full test set** (11,651 matches, 422,396 rows). M2-8 improved all three
full-game metrics over the refit. At draft it still trailed on all three,
by 0.00227 in log loss before rounding.

| Test sample | Model | Log loss | Brier | AUC |
|---|---|---:|---:|---:|
| Draft | M2-8 | 0.66358 | 0.23561 | 0.63587 |
| Draft | M2-3 refit | 0.66132 | 0.23456 | 0.64105 |
| All rows | M2-8 | 0.54317 | 0.18471 | 0.79366 |
| All rows | M2-3 refit | 0.66532 | 0.23646 | 0.63212 |
| Equal match | M2-8 | 0.52128 | 0.17592 | 0.81375 |
| Equal match | M2-3 refit | 0.66132 | 0.23456 | 0.64105 |

**Comparison with PR #14.** Joining new test IDs against the original dataset
found zero in training and 625 in validation. Excluding those 625 from every
model below left 11,026 matches (400,131 rows). The saved PR #14 booster and
calibrator scored its original snapshots reconstructed from the new replays.
All 109 shared inputs matched exactly. For the live comparison, set the two
team neutral kill totals and their difference to NaN in every row. At draft
they were already missing.

| Shared test sample | Model | Log loss | Brier | AUC |
|---|---|---:|---:|---:|
| Draft | M2-8 | 0.66329 | 0.23545 | 0.63698 |
| Draft | M2-3 refit | 0.66109 | 0.23443 | 0.64201 |
| Draft | PR #14 recorded or blanked | 0.66291 | 0.23523 | 0.63883 |
| All rows | M2-8 | 0.54323 | 0.18472 | 0.79364 |
| All rows | M2-3 refit | 0.66510 | 0.23633 | 0.63307 |
| All rows | PR #14 recorded | 0.54194 | 0.18430 | 0.79478 |
| All rows | PR #14 blanked | 0.54438 | 0.18519 | 0.79282 |
| Equal match | M2-8 | 0.52122 | 0.17588 | 0.81385 |
| Equal match | M2-3 refit | 0.66109 | 0.23443 | 0.64201 |
| Equal match | PR #14 recorded | 0.51947 | 0.17535 | 0.81482 |
| Equal match | PR #14 blanked | 0.52176 | 0.17617 | 0.81307 |

**Per-row log loss by phase and UTC start date.** The last four columns use
only the shared holdout. Dec 17 has 6,287 shared matches and Dec 18 has 4,739.

| Slice | Full M2-8 | Full refit | Shared M2-8 | Shared refit | PR #14 recorded | PR #14 blanked |
|---|---:|---:|---:|---:|---:|---:|
| Draft | 0.66358 | 0.66132 | 0.66329 | 0.66109 | 0.66291 | 0.66291 |
| Early (1–9) | 0.63704 | 0.66133 | 0.63694 | 0.66110 | 0.63583 | 0.63715 |
| Mid (10–24) | 0.54505 | 0.66076 | 0.54534 | 0.66051 | 0.54414 | 0.54734 |
| Late (25+) | 0.45703 | 0.67460 | 0.45719 | 0.67441 | 0.45557 | 0.45812 |
| Dec 17 | 0.54369 | 0.66432 | 0.54385 | 0.66384 | 0.54329 | 0.54577 |
| Dec 18 | 0.54242 | 0.66675 | 0.54242 | 0.66675 | 0.54016 | 0.54254 |

**Uncertainty on the shared holdout.** Differences are M2-8 log loss minus
PR #14 log loss with neutral kills blanked. Negative values favor M2-8. The
standard errors cluster snapshots by match because they share a result.

| Sample | Difference ± 1 standard error | p-value |
|---|---:|---:|
| All snapshots | −0.00115 ± 0.00068 | 0.09 |
| Equal match | −0.00053 ± 0.00062 | — |
| Minutes 10–24 | −0.00200 ± 0.00075 | 0.008 |
| Dec 17 | −0.00193 ± 0.00089 | — |
| Dec 18 | −0.00012 ± 0.00104 | — |

The overall gain is **not statistically clear**. The bootstrap 95% confidence
interval for the per-row difference spans zero (−0.00242 to +0.00016).
The main reason to ship M2-8 is that it no longer requires neutral kills,
which live games cannot supply. PR #14 scored better with recorded neutral
kills. Two partial test days give limited evidence about future days or
patches. No tuning followed test scoring.

**Phase calibration.** The charts show the mean predicted probability and actual
Team0 win rate in each nonempty 10-point probability bin. Hollow points have fewer
than 50 rows. The bars show snapshot counts. Multiple snapshots of a game share
its result. On the full test set, weighting each bin's absolute prediction gap
by its row count gives 1.08 percentage points at draft, 0.87 early, 0.49 mid
and 1.00 late. For example, the late 70–80% bin averaged 75.1% predicted
against 73.1% observed across 12,582 rows.

[Draft at 0:00](calibration/draft.png) · [Early at minutes 1–9](calibration/early.png) ·
[Mid at 10–24](calibration/mid.png) · [Late at 25+](calibration/late.png)

### Win probability explanations (M2-5)

`explain.top_factors(snapshot)` defaults to Team0 and up to three factors.
For the matchup endpoint and live panel, reuse a loaded model and the same
hero catalog as the snapshot. Without a name for a pick, the text uses its ID.

```python
result = explain.top_factors(
    vector,
    model=model,
    team="Team1",
    limit=3,
    hero_names={hero.id: hero.name for hero in assets.heroes.values()},
)
```

Prediction and explanation share `WinModel.ordered_row` for key validation,
column order and missing values. LightGBM's `pred_contrib=True` returns one
TreeSHAP contribution per feature and the expected raw score as the last value.
All amounts use the chosen team's **raw log odds** before Platt calibration.
For Team1 negate the base, every contribution and the score. These amounts
are not percentage points. Use `model.predict(vector)` for the calibrated
Team0 probability and its complement for Team1.

`base_value + sum(f.contribution for f in factors) + other = raw_score`.
Rank by absolute contribution after summing related columns. Both teams'
totals and the difference form one factor per stat. Kills, deaths and their
balance share a combat factor. Group each structure type, Mid Boss, each
item tier and item value across teams. All hero indicators form the picks
factor, including unpicked heroes' contributions. Opposing hero matchups
and allied pair win rates have separate factors.

The picks text names at most two heroes and gives each one's team. Only
name a picked hero when both its contribution and the sum for all picked
heroes agree with the full group's sign. Each named pick must contribute
at least as much in absolute terms as the strongest pick with the opposite
sign. If no pick qualifies, say "The hero picks are mixed." The amount
always represents the whole group.

Each factor's `text` describes the snapshot. Its `favors` field follows the
contribution sign, even when a lead favors the enemy in the model. This
describes the prediction without claiming cause and effect. At draft only
picks and historical rates can appear. Move missing groups, time and sample
freshness, ties at the displayed precision, and groups below 0.02 in absolute
raw log odds into `other`, along with any groups outside the top `limit`.
M4-8 must show `favors` beside the text and handle an empty list. The web
panel stays on mock data until M4.

The check used 1,000 M2-8 test matches sampled evenly by match ID at draft
and minutes 1, 2, 5, 15 and 30 where available. Both perspectives on 5,779
snapshots matched the raw booster score to within 8 × 10⁻¹⁵ after adjusting
the sign. With the model loaded, 11,558 calls on the 8 GB Mac took 0.57 ms
at the median and 0.65 ms at the 95th percentile, excluding snapshot construction.

| Sample | Snapshots | Picks shown | Named heroes when picks shown | Fewer than three factors | Empty |
|---|---:|---:|---:|---:|---:|
| Draft | 1,000 | 892 | 739 / 892 | 535 | 4 |
| Later | 4,779 | 2,511 | 2,159 / 2,511 | 712 | 6 |

### Who Counters You (M2-6)

`threats.rank_threats(state, hero_id, priors)` takes a point-in-time
`MatchState` and the same `features.build_priors` result as the win model.
The selected hero must identify one player on either team. The six `Threat`
records include hero ID, slot, total score, three component scores, observed
values, a reason kind and a line of text. Higher scores rank first, with ties
ordered by hero ID then slot. Scores are relative ranking points. They have
no probability interpretation.

The score sums three terms. Only the matchup term applies at draft.

- **Matchup.** Use whole-match results over the preceding 14 complete UTC
  days ([ADR-009](DECISIONS.md#adr-009-whole-match-counters-for-threat-ranking)).
  Look up `(enemy_hero_id, selected_hero_id)` because the first hero earns
  the wins. For each hero, divide total wins by total games across its
  other opponents in the same response. Exclude the focal pair from both
  records. If either lacks other games, omit the matchup term. The expected
  enemy win rate is
  `0.5 + enemy overall rate − selected hero overall rate`, bounded to [0, 1].
  The score is `100 × (observed − expected) × n / (n + 2000)`. The extra
  2,000 games at the expected rate shrink small samples toward zero edge.
  Missing rates or fewer than 100 games contribute zero. The sample limits
  are hand-chosen. The win model still gets the original pair rates.
- **Economy.** Compare the latest known net worth to the median of the six
  enemies. Divide the difference by the larger of that median and 5,000
  souls, clamp to ±0.5 and multiply by 20. The floor limits early swings
  and the cap limits this term to ±10 points.
- **Items.** Use the same comparison for each enemy's total held item prices
  with weight 10 (±5 points). The smaller weight reflects overlap with net
  worth. Count only current inventory, excluding the tier 5 price placeholder
  of 9,999. An item price says nothing about a specific counter effect.

The live weights and caps are hand-chosen. A missing sample disables economy
for all six, and an unknown item ID disables items for all six. Each signal
can still be used independently. Reject future samples and prior windows
that reach match start. The ranker needs no neutral kills.

M4-9 gets the observed `matchup_rate`, `expected_rate` and `matches`. Its
single list ranks current danger. Keep the “Counters you” tag wherever
`counters_you` is true (a shrunk edge of at least 0.5 points), independent
of rank, live resources or the displayed reason. Use the same pre-match
priors throughout the game (ADR-010).
The reason gives the largest qualifying positive contribution. A matchup
must beat at least one other matchup and reach 0.5 points after shrinkage.
Express its estimated edge as extra wins per 1,000 games. A live term needs
one point. When both live terms fall short but together reach one point,
consider their sum and describe both under `resources`. If no signal clears
its threshold, say so even if several small signals add up to a positive score.

#### Replay check

The raw pair rate largely reflected overall hero strength. PR #18 adjusted
for both heroes' records, but a hero never faces itself. Strong heroes
therefore faced a slightly weaker pool of opponents, exaggerating the
apparent counters against them. Weak heroes had the opposite bias.
Leaving the focal pair out of both records gives the heroes a common set
of possible opponents. Their opponent frequencies can still differ.

On the Dec 18 window, the mean absolute shift from zero across heroes
(average edge against each hero, then average absolute values) fell from
0.079 to 0.040 percentage points. Across 1,892 pairs the corrected edges
had standard deviation 0.50 points and maximum absolute value 1.88.
Matchups still varied more against heroes above 52% overall wins than
against those below 48% (mean within-hero standard deviations 0.58 vs 0.46).

**Validation.** Keep PR #18's 100× scale and 0.5-point threshold. In both
validation prior windows the median sampling error `sqrt(r × (1 − r) / n)`
was about 0.15 percentage points. Three times that rounded up to a tenth
remains 0.5 points, a display heuristic. On 11,651 validation drafts,
the share without a clear top counter went from 58.1% to 46.2% for heroes
under 48% and from 15.8% to 22.6% above 52%. The first enemy's kill share
slipped from 16.94% to 16.84%. The correction reduces the baseline bias
without demonstrating higher kill prediction accuracy.

**Test.** Rank each player's enemies at draft, 15:00 and 25:00 in ongoing
matches. Skip two ambiguous selections in one match with the same hero on
both teams. Count every enemy-credited death in the next five minutes,
including repeats. First and first three are shares of those kills. Random
order averages 16.67% and 50%. For each time window, compute each hero's
mean kills per eligible validation match. Divide the first enemy's mean by
the sum for all six enemies and average that expected share over deaths.
Lift is first-place share minus this baseline in percentage points. Agreement
counts complete teams where all six players saw the same first enemy.

| Time | Matches | Enemy kills | Version | First | First three | Expected | Lift | Agreement |
|---|---:|---:|---|---:|---:|---:|---:|---:|
| Draft | 11,651 | 75,330 | PR #18 | 16.87% | 50.47% | 16.44% | +0.43 | 0.013% |
| Draft | 11,651 | 75,330 | Corrected | 16.75% | 50.35% | 16.32% | +0.42 | 0.004% |
| 15:00 | 11,566 | 130,626 | PR #18 | 24.37% | 60.23% | 17.28% | +7.09 | 80.60% |
| 15:00 | 11,566 | 130,626 | Corrected | 24.37% | 60.15% | 17.27% | +7.11 | 79.75% |
| 25:00 | 11,032 | 118,458 | PR #18 | 25.13% | 61.05% | 17.72% | +7.41 | 80.81% |
| 25:00 | 11,032 | 118,458 | Corrected | 25.15% | 61.02% | 17.74% | +7.41 | 79.99% |

The table compares reason percentages before and after excluding the pair.

| Time | Ranks | Matchup | Economy | Items | Resources | None |
|---|---|---:|---:|---:|---:|---:|
| Draft | First | 55.2 → 60.1 | 0 | 0 | 0 | 44.8 → 39.9 |
| Draft | First three | 27.9 → 28.2 | 0 | 0 | 0 | 72.1 → 71.8 |
| 15:00 | First | 0.7 → 0.7 | 75.2 → 75.2 | 22.4 → 22.4 | 1.1 → 1.1 | 0.6 → 0.6 |
| 15:00 | First three | 5.3 → 5.4 | 50.1 → 50.1 | 21.8 → 21.8 | 4.7 → 4.7 | 18.1 → 18.0 |
| 25:00 | First | 0.8 → 0.9 | 83.6 → 83.6 | 13.2 → 13.2 | 1.7 → 1.7 | 0.7 → 0.6 |
| 25:00 | First three | 6.0 → 6.1 | 53.4 → 53.4 | 13.3 → 13.3 | 6.6 → 6.6 | 20.7 → 20.7 |

Using each match's own pre-match window, the first draft pick changed
for 15.6% of players. The share with no clear first-place counter fell
from 58.6% to 46.3% below 48% overall wins and rose from 15.0% to 21.8%
above 52%. These are repeat measurements on the same two test dates.

After the early game the list mostly reflects who's ahead. With live
terms alone, first-place shares were 24.41% and 25.10%. The check
conditions on a death and misses assists, positioning, shared lanes
and pressure that forces retreats.

### Enemy power spikes (M2-7)

Create one `spikes.SpikeDetector(hero_id, priors, assets.heroes)` per
match and selected hero. Pass successive `MatchState` objects to
`update(state)`. Each returned `Spike` carries the enemy hero ID and slot,
observation time in game seconds, kind, text, and either the completed
item IDs or the exact soul lead. Both kinds of alert apply to the current
first enemy from `threats.rank_threats` and anyone with the persistent
“Counters you” tag ([ADR-011](DECISIONS.md#adr-011-power-spikes-for-the-top-threat-and-every-counter)).
The flags `is_top_threat` and `counters_you` capture the reasons at that
instant. If both apply, the detector still emits only one alert per kind.
Alerts follow threat rank, with items before souls for each enemy. The
detector observes all six enemies so a move into first place cannot replay
an old event.

- **Item.** Watch for the first appearance of each shopable tier 4 item ID
  per enemy. The current catalog prices these at 6,400 souls. Ignore sales,
  rebuys, unknown IDs, non-shop items and tier 5 price placeholders. An
  upgrade counts even if it consumes a component. Group simultaneous
  completions into one alert. After an item alert, suppress further item
  alerts for that enemy for 240 seconds. Suppressed events never queue.
- **Souls.** Measure the enemy's lead over the median net worth of the six
  enemies. Alert at the larger of 3,200 souls and 25% of that median. Store
  half the threshold at the crossing. To re-arm, the lead must fall to or
  below both that stored value and half the current threshold. A rising
  threshold alone can never re-arm an unchanged lead. The message rounds to
  the nearest hundred. `soul_lead` keeps the exact difference, including a
  half soul when the two middle values average to a fraction. Both kinds
  of alert can fire together.

Wait for all 12 inventories before the first update. That state establishes
the baseline silently. Feeding partial inventories can turn old items into
new alerts as the remaining data arrives.

Keep the same detector across stream reconnects. Each connection replays
about 27 seconds, so skip states at or before the last processed game time.
Even after `reset()`, an older state raises `ValueError`. Calling `reset()`
on every drop would suppress purchases first seen after a short disconnect.
A gap over 15 game seconds between processed states automatically starts
a fresh baseline in live mode. Seen items, cooldowns and already announced
leads survive. Each update returns new alerts only. The live endpoint must
retain the history per match and selected hero for browser reconnects and late joins.

Missing enemy stat samples or sample times more than three seconds apart
require a fresh baseline for souls only. For a continuous sparse replay,
use `max_gap_s=None`. The alert time is when the change became observable.
A purchase sold between observations can go unseen.

#### Validation replay

All cutoffs are hand-chosen. We used only M2-8 validation matches. Take the
first 1,500 by DuckDB `hash(match_id)`, sort by match ID and cycle through
the 12 players in slot order, one player per match. We chose the cutoffs
on the first 500 before extending eligibility to counters. Alerting for every new major item among the first two threats averaged
8.14 item alerts per player per match. Restricting this to first place
gave 4.61. Cooldowns of 120, 240 and 360 seconds gave 4.12, 3.39 and
2.90 respectively. We retained the four-minute cooldown per enemy
when adding tagged counters.

A fixed 6,400-soul lead missed most early advantages. With a 3,200-soul
floor, thresholds of 20%, 25% and 30% gave 0.82, 0.67 and 0.52 soul alerts
per match on those 500 matches. We chose 25% to stay closest to the old
volume (0.64) while recognizing earlier leads.

On the other 1,000 matches we checked every three seconds from draft to
just before match end (741,668 states). A second pass with only draft,
enemy tier 4 purchases and stat sample times rounded up to the same ticks
(25,905 states) produced identical alerts in all 1,000 matches.

With the top threat and all counters eligible, the new rule moved the
median soul alert ten minutes earlier while adding 0.054 alerts per match.

| Soul rule | Alerts | Before 20:00 | Median time |
|---|---:|---:|---:|
| Fixed 6,400 | 664 | 37 (5.6%) | 30:00 |
| 25% with floor and capped reset | 718 | 327 (45.5%) | 20:00 |

| Kind | Alerts | Per player per match | Before 10:00 | 10:00–24:59 | From 25:00 | Median time |
|---|---:|---:|---:|---:|---:|---:|
| Item | 4,499 | 4.50 | 7 | 1,448 | 3,044 | 28:33 |
| Souls | 718 | 0.72 | 25 | 473 | 220 | 20:00 |
| Both kinds combined | 5,217 | 5.22 | 32 | 1,921 | 3,264 | 27:33 |

The median was five alerts per match, the 90th percentile nine and the
maximum nineteen. There were 26 matches with none and 56 with more than
ten. Among matches with alerts, the median first alert was about 17:32.
Recorded net worth updates only every three to five minutes, so actual
broadcast timing and counts may differ.

Of the 5,217 alerts, 3,298 came from the first threat without a tag,
1,249 from a lower-ranked counter and 670 from a first-ranked counter.
Sixteen states triggered alerts for two different enemies. Alerts covered
4,104 of 11,227 first-time tier 4 completions among the top three enemies
(36.6%, up from 30.1% with only first place eligible). The rest were
outside the alert rule or on cooldown. Multiple items can share an alert.

**How dangerous was the flagged enemy?** For alerts with a full three
minutes on both sides, count whether that enemy killed the selected player
at least once in each interval. For comparison, average that same yes/no
outcome over the other five enemies in the same match after the alert.

| Alert | Cases | Flagged enemy before | Flagged enemy after | Other enemy after, average |
|---|---:|---:|---:|---:|
| Item | 3,879 | 14.26% | 11.52% | 8.60% |
| Souls | 681 | 23.49% | 14.83% | 8.34% |

**Does the alert add information beyond rank and wealth?** Compare the next
three minutes with unflagged enemies at the same threat rank in other
matches. Match on the nearest 30-second checkpoint and within 1,000 souls
of net worth. Require three minutes remaining for both groups and exclude
controls flagged in the preceding three minutes. Average the controls for
each alert, then weight each matched alert equally.

| Alerts | Matched / eligible | Flagged | Controls |
|---|---:|---:|---:|
| Item | 3,780 / 3,879 | 11.46% | 11.42% |
| Souls | 675 / 681 | 14.96% | 14.76% |
| All | 4,455 / 4,560 | 11.99% | 11.92% |

The flagged enemy killed the player more often than a typical opponent
in that match, but about as often as similarly rich enemies at the same
rank. Kill rates were lower after alerts than before them. Treat alerts
as news about a dangerous enemy's equipment or wealth. These results give
little support for predicting a jump in short-term kill risk. The comparison
can reuse controls, omits assists and does not account for hero roles or
proximity. No API or UI integration is included in M2-7.

## Local API (M4-1)

[Run the FastAPI service](../README.md#run-the-local-api) on `127.0.0.1:8000`.
At startup each process loads one `GameAssets` through `load_assets` and closes
its `DeadlockAPIClient`. Requests share the catalog through FastAPI's lifespan state.
Startup fetches missing entries and refreshes heroes, items and build tags
independently once each cache entry reaches 24 hours. To refresh all three
after a patch, prefix the run command with `SOULLEDGER_REFRESH_ASSETS=1`.
The service uses a five-second HTTP timeout and no retries. `make web-assets`
bypasses the disk cache and updates only the demo catalog.

The service requires at least one hero and one upgrade. If a refresh fails
or returns invalid data, the service logs a warning and uses the last valid
copy of that table. Its timestamp stays unchanged, so stale entries are due
again at the next startup. There is no background refresh.

| GET route | Response |
| --- | --- |
| `/health` | HTTP 200 with `status` (`ok` or `degraded`) and `assets_loaded`. |
| `/heroes` | All heroes by name. Filter on `selectable` for the roster picker. |
| `/items` | All upgrades by name. Filter on `shopable` for purchases. |

Both lists preserve IDs that can appear in matches even when the hero or
item is unavailable today. The existing `Hero` and `Item` dataclasses define
the response schemas in `/openapi.json`. If any table has no usable copy,
the service logs the cause and both lists return HTTP 503 with a `detail` message.
Restart to retry. The web demo continues to use its fixture catalog until M4-6.

## Dual-mode live companion

| | 0:00 Instant Matchup Mode | Live Broadcast Mode |
|---|---|---|
| Works for | Any game | Matches found in `/v1/matches/active`, or any live match given by `match_id` (verified in M1-2) |
| Input | The 12 heroes and your hero, loaded or picked by hand | A `match_id` (picked from the active list or entered), then the SSE stream |
| Delay | None | About 35 s, or up to about 105 s (see [findings](#timing)), shown in the UI |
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
| `timeline.py` | Implemented (M1-5) | Reconstructs live-safe player and team states from one complete match. |
| `ingest.py` | Implemented (M1-4) | Saves and describes the manifest and incrementally loads recent `match_player` rows into DuckDB. |
| `assets.py` | Implemented (M1-3) | Typed hero, item and build tag lookups over the REST client cache. |
| `api.py` | Implemented (M1-1) | `DeadlockAPIClient`: one `httpx` client for the REST API. `get_json()` caches responses on disk in `CACHE_DIR` (key: base URL, path and the sorted query, including any query string written into the path, never the API key; per-call `ttl_s`, where `None` never expires and `<= 0` skips the cache; JSON `null` is cached too), retries transport errors, 429 and 5xx (honouring `Retry-After`, else exponential backoff, capped by `max_backoff_s`), paces calls with `min_interval_s`, and raises `DeadlockAPIError` / `RateLimitError`. `stream()` opens uncached streaming GETs such as the live SSE query, with no read timeout by default so idle SSE connections stay open. The API key is sent only in the `X-API-KEY` header. Game assets and analytics share this client. |
| `analytics.py` | Implemented (M1-6) | Cached hero counters, synergy, experimental item WPA, community builds and build statistics. |
| `dataset.py` | Implemented (M2-2, M2-8) | Whole-match sampling, minute snapshots, chronological splits and labeled Parquet export. |
| `features.py` | Implemented (M2-1, M2-8) | Team0 snapshot features with pre-match priors, economy, sample ages, items and objectives. |
| `baseline.py` | Implemented (M2-3) | Draft-only logistic regression baseline at `t = 0`, its metrics and a JSON model loader. |
| `train_win_model.py` | Implemented (M2-4, M2-8) | Fits, calibrates, evaluates and loads the LightGBM win model. |
| `explain.py` | Implemented (M2-5) | Grouped TreeSHAP factors for either team. |
| `threats.py` | Implemented (M2-6) | Six enemies ranked for one hero, with score components, counter tags and reasons. |
| `spikes.py` | Implemented (M2-7) | Item completions and soul lead crossings for the top threat and tagged counters. |
| `recommender.py` | Stub (M3) | Counter-item recommender (`+Win%` per candidate item, reason tags) and community build ranker. |
| `service/app.py` | Implemented (M4-1) | Local FastAPI service for health, heroes and items. |
| `service/live.py` | Stub (M4) | Live adapter: polls active matches, reads the SSE stream, keeps the match state current. |

### Frontend (`web/`)

M1-7 delivered the M4-5 scaffold (ADR-006). Vite builds a React and TypeScript client.
Base UI provides interactive primitives. CSS custom properties in `web/src/style.css`
define colors, typography and spacing. Run `npm ci --prefix web` and `make web-dev`.
Strict TypeScript checks, Vitest with Testing Library and jsdom, and the production
build run under `make check` and in the PR Checker's web job.

`make web-assets` uses `scripts/snapshot_assets.py` and `load_assets` to refresh
`web/src/mock/assets.json` with selectable heroes and shop items. The catalog stores
CDN URLs. A local SVG covers missing artwork. No asset refresh is needed for tests.

`Setup.tsx` accepts a six-per-side roster or a match ID. Both paths use the same
simulated mid-game snapshot in `mock/match.ts`. The chosen hero and roster determine
the displayed players, while stats and recommendations are fixtures. Lane opponents
are paired by row. The ID labels the preview and triggers no live request.
`App.tsx` passes data shaped by `model.ts` into the scoreboard, forecast, threats,
purchases and builds in `Panels.tsx`. M4 will replace the fixture source with
`soulledger.service.app`, including actual draft and broadcast timing. Post-Match (M5)
and Playground (M6) will share the client. The desktop wrapper can load the same build.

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
| Live API probe | `scripts/probe_live_api.py`: captures a live match to `data/raw/` and prints its timing and field summary |
| Local checks | `Makefile`: `make check` runs what CI runs |
| CI | `.github/workflows/pr-check.yml`, `.github/workflows/bible-post-merge.yml` |

## Optional toolkit

Pre-vetted GitHub libraries the Builder may install **just-in-time** in a card's PR when they
simplify implementation or improve polish. None are mandatory—skip them when the standard library
or plain CSS is simpler. All frontend additions must still respect
[ADR-005](DECISIONS.md#adr-005-base-ui-for-frontend-primitives-and-fixed-agent-chats) (Base UI
only for interactive primitives) and
[ADR-006](DECISIONS.md#adr-006-web-stack) (plain CSS with custom properties).

| Layer | Library (GitHub) | Package | When to reach for it |
|---|---|---|---|
| Backend | [`ijl/orjson`](https://github.com/ijl/orjson) | `orjson` | Fast JSON parsing/serialization for the ~900 rows/s SSE stream and FastAPI responses (M4-3, M4-4). |
| Backend | [`florimondmanca/httpx-sse`](https://github.com/florimondmanca/httpx-sse) | `httpx-sse` | Clean SSE client on top of `httpx` for `/v1/matches/demo/live/query` (M4-3). |
| Backend | [`sysid/sse-starlette`](https://github.com/sysid/sse-starlette) | `sse-starlette` | `EventSourceResponse` for streaming live match state from FastAPI to `web/` (M4-4). |
| Backend | [`shap/shap`](https://github.com/shap/shap) | `shap` | Optional `dev` tool for plots; prefer LightGBM's built-in `pred_contrib=True` TreeSHAP in runtime code (M2-5). |
| Bridge | [`openapi-ts/openapi-typescript`](https://github.com/openapi-ts/openapi-typescript) | `openapi-typescript`, `openapi-fetch` | Generate strict TypeScript types and a typed fetch client from FastAPI's `/openapi.json` (M4-1, M4-6). |
| UI style | [`argyleink/open-props`](https://github.com/argyleink/open-props) | `open-props` | Pure CSS custom properties (easings, shadows, scales) that extend `web/src/style.css` with zero JS runtime. |
| UI style | [`joe-bell/cva`](https://github.com/joe-bell/cva) + [`lukeed/clsx`](https://github.com/lukeed/clsx) | `class-variance-authority`, `clsx` | Clean variant classes for Base UI parts and plain CSS (slot colors, threat severity, live/delayed pills). |
| UI style | [`phosphor-icons/react`](https://github.com/phosphor-icons/react) | `@phosphor-icons/react` | SVG icons (including Duotone/Fill weights) suited to SoulLedger's dark serif/gold theme. |
| UI motion | [`barvian/number-flow`](https://github.com/barvian/number-flow) | `@number-flow/react` | Smooth `tabular-nums` transitions for live Win %, souls, CS and `+Win%` updates (M4-7, M4-8). |
| UI motion | [`motiondivision/motion`](https://github.com/motiondivision/motion) | `motion` | Layout and enter/exit transitions for threat reordering and power-spike alerts (M4-9). |
| UI data | [`airbnb/visx`](https://github.com/airbnb/visx) or [`recharts/recharts`](https://github.com/recharts/recharts) | `@visx/*` or `recharts` | Win-probability trend and post-match timeline charts with turning-point markers (M4-8, M5-6). |
| UI data | [`TanStack/table`](https://github.com/TanStack/table) | `@tanstack/react-table` | Headless sorting/grouping for the 12-player scoreboard and WPA table (M4-7, M5-6). |
