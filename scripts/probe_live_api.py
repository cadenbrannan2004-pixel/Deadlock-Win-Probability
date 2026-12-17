"""Capture a live match from the Deadlock live SSE query and summarize it (card M1-2).

    python scripts/probe_live_api.py                    # pick a live Watch-tab match
    python scripts/probe_live_api.py --match-id 123     # spectate by match_id
    python scripts/probe_live_api.py --broadcast-url URL --duration 120

Writes data/raw/live_capture_<label>_<unix time>.json (git-ignored) and prints a summary:
time to first row, update cadence, game clock, spectator delay and field presence.
Without SOULLEDGER_API_KEY, spectating a --match-id not spectated in the last hour uses the
IP's budget of 6 per hour; a --broadcast-url never does. Findings: docs/ARCHITECTURE.md.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import httpx

from soulledger import config
from soulledger.api import DeadlockAPIClient, DeadlockAPIError

LIVE_QUERY = "/v1/matches/demo/live/query"
TICK_RATE = 64  # server ticks per second: BossKilledEvent.gametime == tick / 64
JOIN_TIMEOUT_S = 35.0  # longer than the client's 30 s connect timeout
BURST_GAP_S = 0.5  # arrivals closer than this belong to one broadcast fragment
# Response headers worth recording; the rest are CDN noise.
HEADER_HINTS = ("rate", "retry", "limit", "cache", "content-type", "x-request-id")

# DataFusion SQL: mixed-case column names must be double-quoted.
PLAYER = "m_PlayerDataGlobal__m_"
QUERIES = {
    "players": f"""SELECT tick, entity_index, "m_iTeamNum" AS team,
        "{PLAYER}nHeroID" AS hero_id, "m_steamID" AS steam_id,
        "{PLAYER}iLastHits" AS last_hits, "{PLAYER}iDenies" AS denies,
        "{PLAYER}iGoldNetWorth" AS net_worth, "{PLAYER}iGold" AS unspent_souls,
        "{PLAYER}iCreepGold" AS creep_souls, "{PLAYER}iCreepGoldNeutral" AS neutral_souls,
        "{PLAYER}iCreepGoldDeny" AS deny_souls, "{PLAYER}iPlayerKills" AS kills,
        "{PLAYER}iDeaths" AS deaths, "{PLAYER}iPlayerAssists" AS assists,
        "{PLAYER}iLevel" AS level, "{PLAYER}iHeroDamage" AS hero_damage,
        "{PLAYER}iObjectiveDamage" AS objective_damage, "{PLAYER}bAlive" AS alive,
        "{PLAYER}vecUpgrades" AS upgrades
        FROM CCitadelPlayerController""",
    "rules": """SELECT tick, "m_pGameRules__m_flGameStartTime" AS game_start_time,
        "m_pGameRules__m_nTotalPausedTicks" AS paused_ticks,
        "m_pGameRules__m_bGamePaused" AS paused,
        "m_pGameRules__m_iMidbossKillCount" AS midboss_kills
        FROM CCitadelGameRulesProxy""",
    "purchases": """SELECT tick, userid, ability_id, sell, quickbuy
        FROM ItemPurchaseNotificationEvent""",
    "kills": """SELECT tick, entindex_victim, entindex_attacker, entindex_assisters,
        victim_team_number, killfeed_gold FROM HeroKilledEvent""",
    "bosses": """SELECT tick, objective_team, entity_killed_class, gametime,
        bosses_remaining FROM BossKilledEvent""",
}
PLAYER_FIELDS = (
    "last_hits",
    "denies",
    "net_worth",
    "unspent_souls",
    "creep_souls",
    "neutral_souls",
    "deny_souls",
    "kills",
    "deaths",
    "assists",
    "level",
    "hero_damage",
    "objective_damage",
    "upgrades",
)


def item_ids(upgrades: list[str] | None) -> list[int]:
    """Item ids from m_vecUpgrades: each entry's first 4 bytes, little-endian.

    The ids match /v1/assets/items and ItemPurchaseNotificationEvent.ability_id.
    """
    return [int.from_bytes(bytes.fromhex(h)[:4], "little") for h in upgrades or []]


def parse_sse(lines: Iterable[str]) -> Iterator[tuple[str, str]]:
    """Yield (event, data) per Server-Sent Event; event defaults to "message"."""
    event, data = "message", []
    for line in lines:
        line = line.rstrip("\r")
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = "message", []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            event = value
        elif field == "data":
            data.append(value)
    if data:
        yield event, "\n".join(data)


def _decode(data: str) -> Any:
    try:
        return json.loads(data)
    except ValueError:
        return data


def stream_query(
    client: DeadlockAPIClient,
    name: str,
    params: dict[str, Any],
    deadline: float,
    events: list[dict[str, Any]],
    http: dict[str, Any],
    *,
    clock: Callable[[], float] = time.time,
    on_first: Callable[[], None] = lambda: None,
    stop: threading.Event | None = None,
    register: Callable[[httpx.Response | None], None] = lambda r: None,
) -> None:
    """Read one live query until `deadline`, appending every SSE event to `events`.

    `register(response)` hands the open response to the caller, which closes it to stop a
    quiet stream at the deadline; `register(None)` withdraws it. Errors raised after `stop`
    is set come from that intentional close and are not recorded.
    """
    stop = stop or threading.Event()
    started = clock()
    try:
        with client.stream(LIVE_QUERY, params=params) as r:
            register(r)
            http[name] = {
                "status": r.status_code,
                "opened_after_s": round(clock() - started, 3),
                "headers": {
                    k: v
                    for k, v in r.headers.items()
                    if any(h in k.lower() for h in HEADER_HINTS)
                },
            }
            for event, data in parse_sse(r.iter_lines()):
                events.append(
                    {"t": clock(), "q": name, "event": event, "data": _decode(data)}
                )
                on_first()
                if event == "end" or clock() >= deadline:
                    break
    except Exception as exc:
        if (
            not stop.is_set()
        ):  # after stop, capture() closed it on purpose: not an error
            _record_error(http.setdefault(name, {}), exc)
    finally:
        register(None)
        if stop.is_set():
            http.setdefault(name, {})["closed_at_deadline"] = True
        http.setdefault(name, {})["ended_after_s"] = round(clock() - started, 3)
        on_first()


def _record_error(entry: dict[str, Any], exc: Exception) -> None:
    if isinstance(
        exc, DeadlockAPIError
    ):  # HTTP error, or the server dropping the stream
        entry.setdefault("status", exc.status_code)
        cause = exc.__cause__
        body = str(exc).rpartition(" returned ")[2]  # the URL is long; keep the body
        entry["error"] = (repr(cause) if cause else body)[:300]
    else:
        entry["error"] = repr(exc)[:300]


def capture(
    client: DeadlockAPIClient,
    target: dict[str, Any],
    duration_s: float,
    queries: dict[str, str] = QUERIES,
    *,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Run every query against one match at once for `duration_s` seconds.

    `target` is {"match_id": ...} or {"broadcast_url": ...}. With a match_id the first query
    runs alone until it answers, so only it spectates the lobby; the rest hit the API's cache.
    If that first query is rate-limited, the rest are not sent. At the deadline every
    stream still open is closed, and all workers are joined before this returns.
    """
    events: list[dict[str, Any]] = []
    http: dict[str, Any] = {}
    started = clock()
    deadline = started + duration_s
    stop = threading.Event()
    lock = threading.Lock()
    responses: dict[str, httpx.Response] = {}

    def registrar(name: str) -> Callable[[httpx.Response | None], None]:
        def register(r: httpx.Response | None) -> None:
            with lock:
                if r is None:
                    responses.pop(name, None)
                elif stop.is_set():  # opened after the deadline: close it right away
                    r.close()
                else:
                    responses[name] = r

        return register

    threads = []
    for i, (name, sql) in enumerate(queries.items()):
        answered = threading.Event()
        t = threading.Thread(
            target=stream_query,
            args=(client, name, {**target, "query": sql}, deadline, events, http),
            kwargs={
                "clock": clock,
                "on_first": answered.set,
                "stop": stop,
                "register": registrar(name),
            },
            daemon=True,
        )
        t.start()
        threads.append(t)
        if i == 0 and "match_id" in target:
            answered.wait(timeout=60)
            if http.get(name, {}).get("status") == 429:
                break  # spectate budget spent: the other queries would only add 429s
    for t in threads:  # streams that end on their own finish here
        t.join(timeout=max(0.0, deadline - clock()))
    stop.set()
    with lock:
        for r in responses.values():
            r.close()  # unblocks a reader waiting on a quiet stream
    for t in threads:  # a stream still connecting is bounded by the client's timeout
        t.join(timeout=JOIN_TIMEOUT_S)
    events.sort(key=lambda e: e["t"])
    return {
        "target": target,
        "started_at": started,
        "duration_s": duration_s,
        "queries": queries,
        "http": http,
        "events": list(events),
    }


def bursts(rows: list[dict[str, Any]], gap_s: float = BURST_GAP_S) -> list[list[dict]]:
    """Group rows into arrival bursts: runs whose arrival gaps are under `gap_s`."""
    groups: list[list[dict]] = []
    for r in rows:
        if not groups or r["t"] - groups[-1][-1]["t"] >= gap_s:
            groups.append([])
        groups[-1].append(r)
    return groups


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 3) if values else None


def summarize(
    cap: dict[str, Any],
    start_time: float | None = None,
    tick_rate: float = TICK_RATE,
) -> dict[str, Any]:
    """Metrics from a capture. `start_time` is the match's /v1/matches/active start_time."""
    started = cap["started_at"]
    out: dict[str, Any] = {"target": cap["target"], "http": cap["http"], "queries": {}}
    for name in cap["queries"]:
        evs = [e for e in cap["events"] if e["q"] == name]
        rows = [
            e for e in evs if e["event"] == "message" and isinstance(e["data"], dict)
        ]
        ticks = sorted({r["data"]["tick"] for r in rows if "tick" in r["data"]})
        times = [r["t"] for r in rows]
        groups = bursts(rows)
        starts = [g[0]["t"] for g in groups]
        spans = [
            len({r["data"].get("tick") for r in g}) for g in groups[1:]
        ]  # the first burst is the catch-up backlog
        out["queries"][name] = {
            "events": dict(Counter(e["event"] for e in evs)),
            "rows": len(rows),
            "distinct_ticks": len(ticks),
            "rows_per_tick": round(len(rows) / len(ticks), 2) if ticks else None,
            "first_row_after_s": round(times[0] - started, 3) if times else None,
            "first_tick": ticks[0] if ticks else None,
            "last_tick": ticks[-1] if ticks else None,
            "bursts": len(groups),
            "first_burst_ticks": len({r["data"].get("tick") for r in groups[0]})
            if groups
            else None,
            "median_burst_interval_s": _median(
                [b - a for a, b in zip(starts, starts[1:])]
            ),
            "median_ticks_per_burst": _median(spans),
            "errors": [e["data"] for e in evs if e["event"] == "error"],
        }
    rows = [  # hero players only: spectator controllers have hero_id 0
        e["data"]
        for e in cap["events"]
        if e["q"] == "players"
        and e["event"] == "message"
        and isinstance(e["data"], dict)
        and e["data"].get("hero_id")
    ]
    out["player_fields"] = {
        f: {
            "present": round(sum(r.get(f) is not None for r in rows) / len(rows), 3),
            "nonzero": round(sum(bool(r.get(f)) for r in rows) / len(rows), 3),
        }
        for f in PLAYER_FIELDS
        if rows
    }
    latest = {r["entity_index"]: r for r in rows}
    out["players_seen"] = len(latest)
    out["latest_players"] = [
        {**r, "item_ids": item_ids(r.get("upgrades"))} for r in latest.values()
    ]
    out["timing"] = timing(cap, start_time, tick_rate)
    return out


def _tick_arrivals(cap: dict[str, Any]) -> list[tuple[float, int]]:
    """(arrival time, tick) of the first row of each new tick, any query."""
    seen, out = set(), []
    for e in cap["events"]:
        tick = e["data"].get("tick") if isinstance(e["data"], dict) else None
        if e["event"] == "message" and tick is not None and tick not in seen:
            seen.add(tick)
            out.append((e["t"], tick))
    return out


def timing(
    cap: dict[str, Any], start_time: float | None, tick_rate: float = TICK_RATE
) -> dict[str, Any]:
    """Game clock and spectator delay at the newest tick received.

    game_time_s is the in-game clock: (tick - paused ticks) / tick rate - game start.
    delay_vs_start_s compares wall time with start_time + server time (tick / tick rate).
    It assumes start_time marks server time 0; if it marks the in-game 0:00 instead, the
    real delay is larger by game_start_time (about 60 s).
    """
    arrivals = _tick_arrivals(cap)
    rules = [
        e["data"]
        for e in cap["events"]
        if e["q"] == "rules" and e["event"] == "message" and isinstance(e["data"], dict)
    ]
    if not arrivals:
        return {}
    t, tick = max(arrivals, key=lambda a: a[1])
    out: dict[str, Any] = {
        "newest_tick": tick,
        "server_time_s": round(tick / tick_rate, 1),
    }
    if rules:
        r = rules[-1]
        paused = r.get("paused_ticks") or 0
        out["game_time_s"] = round(
            (tick - paused) / tick_rate - (r.get("game_start_time") or 0), 1
        )
    if start_time is not None:
        out["delay_vs_start_s"] = round(t - (start_time + tick / tick_rate), 1)
    return out


def write_capture(cap: dict[str, Any], summary: dict[str, Any], out_dir: Path) -> Path:
    target = cap["target"]
    url = target.get("broadcast_url", "")
    label = target.get("match_id") or url.rstrip("/").rsplit("/", 1)[-1]
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"live_capture_{label}_{int(cap['started_at'])}.json"
    path.write_text(json.dumps({"summary": summary, **cap}), encoding="utf-8")
    return path


def _match_id_from_url(url: str) -> int | None:
    head = url.rstrip("/").rsplit("/", 1)[-1].split("_", 1)[0]
    return int(head) if head.isdigit() else None


def discover(client: DeadlockAPIClient) -> dict[str, Any]:
    """Watch-tab matches, broadcast URLs, and how far the two lists overlap."""
    active = client.get_json("/v1/matches/active", ttl_s=0) or []
    urls = client.get_json("/v1/matches/live/urls", ttl_s=0) or []
    by_id = {m["match_id"]: m for m in active}
    listed = {u["match_id"] for u in urls}
    return {
        "active": by_id,
        "urls": urls,
        "active_count": len(by_id),
        "urls_count": len(listed),
        "urls_in_active": len(listed & by_id.keys()),
        "urls_not_in_active": sorted(listed - by_id.keys()),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = ap.add_mutually_exclusive_group()
    source.add_argument("--match-id", type=int, help="spectate this match by match_id")
    source.add_argument(
        "--broadcast-url", help="use this broadcast URL from /live/urls"
    )
    ap.add_argument("--duration", type=float, default=180.0, help="seconds to capture")
    ap.add_argument("--out", type=Path, default=config.RAW_DIR)
    args = ap.parse_args(argv)

    with DeadlockAPIClient() as client:
        found = discover(client)
        print(
            f"active: {found['active_count']} matches; live/urls: {found['urls_count']}, "
            f"{found['urls_in_active']} in active, "
            f"{len(found['urls_not_in_active'])} not in active"
        )
        if args.match_id:
            target, match_id = {"match_id": args.match_id}, args.match_id
        elif args.broadcast_url:
            target = {"broadcast_url": args.broadcast_url}
            match_id = _match_id_from_url(args.broadcast_url)
        else:  # the freshest broadcast of a Watch-tab match, so start_time is known
            listed = [u for u in found["urls"] if u["match_id"] in found["active"]]
            if not listed:
                print(
                    "no broadcast URL for a Watch-tab match right now", file=sys.stderr
                )
                return 1
            pick = max(listed, key=lambda u: u.get("updated_at") or 0)
            target, match_id = (
                {"broadcast_url": pick["broadcast_url"]},
                pick["match_id"],
            )
        match = found["active"].get(match_id)
        print(f"capturing {target} for {args.duration:.0f}s ...")
        cap = capture(client, target, args.duration)
    cap["match_id"] = match_id
    cap["in_active"] = match is not None
    cap["in_live_urls"] = match_id in {u["match_id"] for u in found["urls"]}
    cap["active_match"] = match
    cap["discovery"] = {k: v for k, v in found.items() if k not in ("active", "urls")}
    summary = summarize(cap, start_time=match and match.get("start_time"))
    summary.update(
        match_id=match_id, in_active=cap["in_active"], in_live_urls=cap["in_live_urls"]
    )
    path = write_capture(cap, summary, args.out)
    brief = {k: v for k, v in summary.items() if k != "latest_players"}
    print(json.dumps(brief, indent=2, default=str))
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
