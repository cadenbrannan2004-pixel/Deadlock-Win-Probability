import importlib.util
import json
import threading
import time
from pathlib import Path

import httpx
import pytest

from soulledger.api import DeadlockAPIClient

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "probe_live_api.py"
_spec = importlib.util.spec_from_file_location("probe_live_api", SCRIPT)
probe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe)

# Trimmed from a real capture of /v1/matches/demo/live/query (match 155778804).
PLAYER_ROW = {
    "tick": 82953,
    "entity_index": 1,
    "team": 2,
    "hero_id": 84,
    "last_hits": 105,
    "denies": 1,
    "net_worth": 18717,
    "creep_souls": 0,
    "kills": 0,
    "deaths": 5,
    "assists": 2,
    "upgrades": ["aea4060500000000", "84daa8a800000000"],
}
SSE_BODY = (
    "event: status\n"
    'data: {"message": "Broadcast relay not ready yet (attempt 1), retrying..."}\n'
    "\n"
    ": ping\n"
    "\n"
    f"data: {json.dumps(PLAYER_ROW)}\n"
    "\n"
    "event: end\n"
    "data: {}\n"
    "\n"
)


def client_for(handler, tmp_path):
    return DeadlockAPIClient(
        base_url="https://api.test",
        api_key="",
        cache_dir=tmp_path / "cache",
        transport=httpx.MockTransport(handler),
    )


def sse_response(body=SSE_BODY):
    return httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=body.encode()
    )


def test_parse_sse_events_comments_and_multiline_data():
    lines = [
        "event: status",
        'data: {"message": "retrying"}',
        "",
        ": ping",
        "",
        'data:{"tick": 1}',
        "",
        "data: line one",
        "data: line two",
        "",
        "event: error",
        'data: {"status": 400}',
    ]  # no blank line after the last event: it is still yielded
    assert list(probe.parse_sse(lines)) == [
        ("status", '{"message": "retrying"}'),
        ("message", '{"tick": 1}'),
        ("message", "line one\nline two"),
        ("error", '{"status": 400}'),
    ]


def test_parse_sse_strips_crlf_and_decode_keeps_non_json():
    events = list(probe.parse_sse(["event: status\r", "data: not json\r", "\r"]))
    assert events == [("status", "not json")]
    assert probe._decode("not json") == "not json"
    assert probe._decode('{"tick": 1}') == {"tick": 1}


class QuietStream(httpx.SyncByteStream):
    """Sends one row, then blocks like a quiet SSE stream until the response is closed."""

    def __init__(self):
        self.closed = threading.Event()

    def __iter__(self):
        yield b'data: {"tick": 1}\n\n'
        self.closed.wait(timeout=10)

    def close(self):
        self.closed.set()


class DroppedStream(httpx.SyncByteStream):
    """Sends one row, then the server drops the connection."""

    def __iter__(self):
        yield b'data: {"tick": 1}\n\n'
        raise httpx.RemoteProtocolError("peer closed connection")


def test_capture_closes_quiet_stream_at_deadline_without_error(tmp_path):
    quiet = QuietStream()

    def handler(request):
        return httpx.Response(200, stream=quiet)

    before = threading.active_count()
    started = time.monotonic()
    with client_for(handler, tmp_path) as client:
        cap = probe.capture(client, {"broadcast_url": "u"}, 0.3, queries={"a": "1"})
    assert time.monotonic() - started < 5
    assert quiet.closed.is_set()
    assert threading.active_count() == before  # every worker joined
    assert cap["http"]["a"]["closed_at_deadline"] is True
    assert "error" not in cap["http"]["a"]
    assert [e["data"] for e in cap["events"]] == [{"tick": 1}]


@pytest.mark.parametrize(
    "reply, status, error",
    [
        (lambda: httpx.Response(504, text="Gateway Timeout"), 504, "Gateway Timeout"),
        (
            lambda: httpx.Response(200, stream=DroppedStream()),
            200,
            "RemoteProtocolError",
        ),
    ],
)
def test_capture_records_http_errors_and_disconnects(tmp_path, reply, status, error):
    with client_for(lambda request: reply(), tmp_path) as client:
        cap = probe.capture(client, {"broadcast_url": "u"}, 5, queries={"a": "1"})
    entry = cap["http"]["a"]
    assert entry["status"] == status
    assert error in entry["error"]
    assert "closed_at_deadline" not in entry


def test_capture_records_connect_error(tmp_path):
    def handler(request):
        raise httpx.ConnectError("no route", request=request)

    with client_for(handler, tmp_path) as client:
        cap = probe.capture(client, {"broadcast_url": "u"}, 5, queries={"a": "1"})
    assert "ConnectError" in cap["http"]["a"]["error"]
    assert cap["events"] == []


def test_write_capture_label_ignores_trailing_slash(tmp_path):
    cap = {**fake_capture(), "target": {"broadcast_url": "http://x/tv/1_2/"}}
    path = probe.write_capture(cap, {}, tmp_path)
    assert path.name == "live_capture_1_2_100.json"


def test_item_ids_decode_little_endian_u32():
    # 84321454 is an id from /v1/assets/items, seen both here and in purchase events.
    assert probe.item_ids(["aea4060500000000", "84daa8a800000000"]) == [
        84321454,
        2829638276,
    ]
    assert probe.item_ids(None) == []


def test_capture_records_events_status_and_params(tmp_path):
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return sse_response()

    with client_for(handler, tmp_path) as client:
        cap = probe.capture(
            client, {"match_id": 7}, duration_s=5, queries={"a": "SELECT 1", "b": "X"}
        )

    assert sorted(p["query"] for p in seen) == ["SELECT 1", "X"]
    assert all(p["match_id"] == "7" for p in seen)
    assert cap["http"]["a"]["status"] == 200
    assert "ended_after_s" in cap["http"]["a"]
    a_events = [(e["event"], e["data"]) for e in cap["events"] if e["q"] == "a"]
    assert a_events == [
        (
            "status",
            {"message": "Broadcast relay not ready yet (attempt 1), retrying..."},
        ),
        ("message", PLAYER_ROW),
        ("end", {}),
    ]


def test_capture_records_rate_limit_without_raising(tmp_path):
    body = {"status": 429, "error": {"type": "IP", "quota": {"limit": 6}}}

    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429, headers={"retry-after": "3273"}, json=body)

    with client_for(handler, tmp_path) as client:
        cap = probe.capture(client, {"match_id": 7}, 5, queries={"a": "1", "b": "2"})

    assert len(calls) == 1  # the second query is skipped once the spectate is refused
    assert "b" not in cap["http"]
    assert cap["events"] == []
    assert cap["http"]["a"]["status"] == 429
    assert '"limit":6' in cap["http"]["a"]["error"]


def ev(t, q, data, event="message"):
    return {"t": t, "q": q, "event": event, "data": data}


def player(tick, idx, **kw):
    return {"tick": tick, "entity_index": idx, "hero_id": idx and 10 + idx, **kw}


def fake_capture():
    """A catch-up burst of 3 ticks, then two 2-tick fragments 3 s apart."""
    events = [
        ev(100.5, "rules", {"tick": 1000, "game_start_time": 60.0, "paused_ticks": 64})
    ]
    for t, ticks in [
        (101.0, [1000, 1001, 1002]),
        (104.0, [1003, 1004]),
        (107.0, [1005, 1006]),
    ]:
        for i, tick in enumerate(ticks):
            for idx in (1, 2, 0):  # 0: a spectator controller with no hero
                denies = 1 if idx == 1 else 0
                events.append(
                    ev(
                        t + i * 0.01,
                        "players",
                        player(tick, idx, last_hits=5, denies=denies),
                    )
                )
    events.append(ev(105.0, "players", {"status": 400, "error": "bad"}, event="error"))
    events.sort(key=lambda e: e["t"])
    return {
        "target": {"broadcast_url": "http://x/tv/155778804_603024443"},
        "started_at": 100.0,
        "duration_s": 10,
        "queries": {"players": "...", "rules": "...", "kills": "..."},
        "http": {},
        "events": events,
    }


def test_summarize_cadence_fields_and_timing():
    s = probe.summarize(fake_capture(), start_time=0.0)

    players = s["queries"]["players"]
    assert players["rows"] == 21
    assert players["distinct_ticks"] == 7
    assert players["first_row_after_s"] == 1.0
    assert players["bursts"] == 3
    assert players["first_burst_ticks"] == 3
    assert players["median_burst_interval_s"] == 3.0
    assert players["median_ticks_per_burst"] == 2
    assert players["errors"] == [{"status": 400, "error": "bad"}]
    assert s["queries"]["kills"]["rows"] == 0

    assert s["players_seen"] == 2  # the hero_id 0 controller is not a player
    assert s["player_fields"]["last_hits"] == {"present": 1.0, "nonzero": 1.0}
    assert s["player_fields"]["denies"] == {"present": 1.0, "nonzero": 0.5}
    assert s["player_fields"]["upgrades"] == {"present": 0.0, "nonzero": 0.0}

    timing = s["timing"]
    assert timing["newest_tick"] == 1006
    assert timing["server_time_s"] == pytest.approx(1006 / 64, abs=0.05)
    assert timing["game_time_s"] == pytest.approx((1006 - 64) / 64 - 60, abs=0.05)
    # newest tick 1006 arrived at t=107.01; start_time 0 puts server time 0 at t=0
    assert timing["delay_vs_start_s"] == pytest.approx(107.01 - 1006 / 64, abs=0.05)


def test_summarize_without_rows_or_start_time():
    cap = {**fake_capture(), "events": []}
    s = probe.summarize(cap)
    assert s["timing"] == {}
    assert s["player_fields"] == {}
    assert s["queries"]["players"]["median_burst_interval_s"] is None


def test_write_capture_names_file_and_keeps_summary(tmp_path):
    cap = fake_capture()
    path = probe.write_capture(cap, {"rows": 1}, tmp_path / "raw")
    assert path.name == "live_capture_155778804_603024443_100.json"
    saved = json.loads(path.read_text())
    assert saved["summary"] == {"rows": 1}
    assert len(saved["events"]) == len(cap["events"])


def test_discover_overlap_and_match_id_from_url(tmp_path):
    active = [{"match_id": 1, "start_time": 10}, {"match_id": 2, "start_time": 20}]
    urls = [
        {"match_id": 2, "broadcast_url": "http://x/tv/2_9"},
        {"match_id": 3, "broadcast_url": "http://x/tv/3_9"},
    ]

    def handler(request):
        return httpx.Response(
            200, json=active if "active" in request.url.path else urls
        )

    with client_for(handler, tmp_path) as client:
        found = probe.discover(client)
    assert (found["active_count"], found["urls_count"]) == (2, 2)
    assert found["urls_in_active"] == 1
    assert found["urls_not_in_active"] == [3]
    assert probe._match_id_from_url("http://x/tv/155778804_603024443") == 155778804
    assert probe._match_id_from_url("http://x/tv/") is None
