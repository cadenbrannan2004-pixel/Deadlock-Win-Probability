import json
from datetime import datetime, timezone
from email.utils import format_datetime

import httpx
import pytest

from soulledger.api import (
    DeadlockAPIClient,
    DeadlockAPIError,
    RateLimitError,
    canonical_params,
    parse_retry_after,
)

# Recorded-style payloads, trimmed from real api.deadlock-api.com responses.
HEROES = [
    {
        "id": 1,
        "class_name": "hero_inferno",
        "name": "Infernus",
        "player_selectable": True,
    },
    {
        "id": 2,
        "class_name": "hero_gigawatt",
        "name": "Seven",
        "player_selectable": True,
    },
]
COUNTERS = [
    {"hero_id": 1, "enemy_hero_id": 2, "wins": 5120, "matches_played": 10044},
]


class Fake:
    """Fake clock and sleep: sleeping advances the clock, so nothing really waits."""

    def __init__(self):
        self.now = 1_800_000_000.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s


def make(tmp_path, responses, **kwargs):
    """Client whose transport replays `responses` (Response, exception or callable) in order."""
    fake = Fake()
    requests = []
    queue = list(responses)

    def handler(request):
        requests.append(request)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    client = DeadlockAPIClient(
        base_url="https://api.test/",
        api_key="secret-key",
        cache_dir=tmp_path,
        transport=httpx.MockTransport(handler),
        sleep=fake.sleep,
        clock=fake.clock,
        **kwargs,
    )
    return client, requests, fake


def ok(data, **headers):
    # content=, not json=: httpx sends no body at all for json=None.
    return httpx.Response(
        200,
        content=json.dumps(data).encode(),
        headers={"content-type": "application/json", **headers},
    )


def test_cache_miss_then_hit(tmp_path):
    client, requests, _ = make(tmp_path, [ok(HEROES)])
    with client:
        assert client.get_json("/v1/assets/heroes") == HEROES
        assert client.get_json("v1/assets/heroes") == HEROES
    assert len(requests) == 1
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_ttl_expiry_and_bypass(tmp_path):
    client, requests, fake = make(
        tmp_path, [ok(HEROES), ok(HEROES), ok(HEROES), ok(HEROES)]
    )
    client.get_json("/v1/assets/heroes", ttl_s=60)
    fake.now += 59
    client.get_json("/v1/assets/heroes", ttl_s=60)
    assert len(requests) == 1
    fake.now += 2
    client.get_json("/v1/assets/heroes", ttl_s=60)
    assert len(requests) == 2
    client.get_json("/v1/assets/heroes", use_cache=False)
    client.get_json("/v1/assets/heroes", ttl_s=0)
    assert len(requests) == 4
    fake.now += 10**9
    client.get_json("/v1/assets/heroes", ttl_s=None)  # never expires
    assert len(requests) == 4


def test_cache_key_is_canonical_and_holds_no_secret(tmp_path):
    client, requests, _ = make(tmp_path, [ok(COUNTERS)])
    path = "/v1/analytics/hero-counter-stats"
    client.get_json(
        path, params={"min_unix_timestamp": 100, "hero_ids": [2, 1], "x": None}
    )
    client.get_json(path, params={"hero_ids": [1, 2], "min_unix_timestamp": "100"})
    assert len(requests) == 1
    assert requests[0].headers["X-API-KEY"] == "secret-key"
    assert "secret-key" not in str(requests[0].url)
    (entry_file,) = tmp_path.glob("*.json")
    assert "secret-key" not in entry_file.read_text()
    entry = json.loads(entry_file.read_text())
    assert entry["status_code"] == 200
    assert entry["url"] == f"{path}?hero_ids=1&hero_ids=2&min_unix_timestamp=100"
    assert entry["data"] == COUNTERS


def test_canonical_params():
    assert canonical_params({"b": True, "a": [3, None, 1], "c": None}) == [
        ("a", "1"),
        ("a", "3"),
        ("b", "true"),
    ]


def test_corrupt_cache_refetches(tmp_path):
    client, requests, _ = make(tmp_path, [ok(HEROES), ok(HEROES)])
    client.get_json("/v1/assets/heroes")
    (entry_file,) = tmp_path.glob("*.json")
    entry_file.write_text('{"cached_at": 1, "da')
    assert client.get_json("/v1/assets/heroes") == HEROES
    assert len(requests) == 2
    assert json.loads(entry_file.read_text())["data"] == HEROES
    assert not list(tmp_path.glob("*.tmp"))


def test_retries_5xx_and_transport_errors_with_backoff(tmp_path):
    responses = [
        httpx.Response(500),
        httpx.ConnectError("boom"),
        httpx.Response(503),
        ok(HEROES),
    ]
    client, requests, fake = make(tmp_path, responses, backoff_base_s=0.5)
    assert client.get_json("/v1/assets/heroes") == HEROES
    assert len(requests) == 4
    assert fake.sleeps == [0.5, 1.0, 2.0]


def test_retries_exhausted_raises(tmp_path):
    client, requests, _ = make(tmp_path, [httpx.Response(502)] * 3, max_retries=2)
    with pytest.raises(DeadlockAPIError) as exc:
        client.get_json("/v1/assets/heroes")
    assert exc.value.status_code == 502
    assert len(requests) == 3
    assert not list(tmp_path.glob("*.json"))


def test_transport_errors_exhausted_raise(tmp_path):
    client, _, _ = make(tmp_path, [httpx.ReadTimeout("slow")] * 2, max_retries=1)
    with pytest.raises(DeadlockAPIError) as exc:
        client.get_json("/v1/assets/heroes")
    assert exc.value.status_code is None


def test_429_numeric_retry_after_then_success(tmp_path):
    responses = [httpx.Response(429, headers={"Retry-After": "7"}), ok(HEROES)]
    client, requests, fake = make(tmp_path, responses)
    assert client.get_json("/v1/assets/heroes") == HEROES
    assert fake.sleeps == [7.0]


def test_429_http_date_retry_after_is_clamped(tmp_path):
    fake_now = Fake().now
    soon = format_datetime(
        datetime.fromtimestamp(fake_now + 30, timezone.utc), usegmt=True
    )
    late = format_datetime(
        datetime.fromtimestamp(fake_now + 3600, timezone.utc), usegmt=True
    )
    responses = [
        httpx.Response(429, headers={"Retry-After": soon}),
        httpx.Response(429, headers={"Retry-After": late}),
        ok(HEROES),
    ]
    client, _, fake = make(tmp_path, responses, max_backoff_s=60)
    assert client.get_json("/v1/assets/heroes") == HEROES
    assert fake.sleeps == [30.0, 60.0]


def test_429_exhausted_raises_rate_limit_error(tmp_path):
    responses = [httpx.Response(429, headers={"Retry-After": "5"})] * 2
    client, _, _ = make(tmp_path, responses, max_retries=1)
    with pytest.raises(RateLimitError) as exc:
        client.get_json("/v1/matches/active")
    assert exc.value.status_code == 429
    assert exc.value.retry_after == 5.0
    assert exc.value.url == "https://api.test/v1/matches/active"


def test_404_is_not_retried(tmp_path):
    client, requests, fake = make(
        tmp_path, [httpx.Response(404, json={"error": "not found"})]
    )
    with pytest.raises(DeadlockAPIError) as exc:
        client.get_json("/v1/matches/1/metadata")
    assert not isinstance(exc.value, RateLimitError)
    assert exc.value.status_code == 404
    assert len(requests) == 1
    assert fake.sleeps == []


def test_min_interval_paces_requests(tmp_path):
    client, _, fake = make(tmp_path, [ok(1), ok(2), ok(3)], min_interval_s=2.0)
    client.get_json("/a", use_cache=False)
    fake.now += 0.5
    client.get_json("/b", use_cache=False)
    fake.now += 5
    client.get_json("/c", use_cache=False)
    assert fake.sleeps == [1.5]


def test_stream_sends_key_and_yields_chunks(tmp_path):
    sse = b'event: tick\ndata: {"game_time": 60}\n\nevent: tick\ndata: {"game_time": 61}\n\n'
    response = httpx.Response(
        200, content=sse, headers={"content-type": "text/event-stream"}
    )
    client, requests, _ = make(tmp_path, [response])
    with client.stream("/v1/matches/demo/live/query", params={"match_id": 42}) as r:
        lines = [line for line in r.iter_lines() if line.startswith("data:")]
    assert lines == ['data: {"game_time": 60}', 'data: {"game_time": 61}']
    assert requests[0].headers["X-API-KEY"] == "secret-key"
    assert requests[0].url.params["match_id"] == "42"


def test_stream_raises_on_rate_limit(tmp_path):
    client, _, _ = make(tmp_path, [httpx.Response(429, headers={"Retry-After": "600"})])
    with pytest.raises(RateLimitError) as exc:
        with client.stream("/v1/matches/demo/live/query"):
            pass
    assert exc.value.retry_after == 600.0


def test_no_api_key_sends_no_header(tmp_path, monkeypatch):
    monkeypatch.setattr("soulledger.config.API_KEY", None)
    seen = []
    transport = httpx.MockTransport(lambda r: seen.append(r) or ok(HEROES))
    with DeadlockAPIClient(
        base_url="https://api.test", cache_dir=tmp_path, transport=transport
    ) as c:
        c.get_json("/v1/assets/heroes")
    assert "X-API-KEY" not in seen[0].headers


def test_query_in_path_is_kept_and_merged(tmp_path):
    client, requests, _ = make(tmp_path, [ok(COUNTERS)])
    path = "/v1/analytics/hero-counter-stats"
    client.get_json(f"{path}?min_matches=10&flag=", params={"hero_ids": [2, 1]})
    client.get_json(path, params={"flag": "", "hero_ids": [1, 2], "min_matches": 10})
    assert len(requests) == 1
    assert requests[0].url.path == path
    assert sorted(requests[0].url.params.multi_items()) == [
        ("flag", ""),
        ("hero_ids", "1"),
        ("hero_ids", "2"),
        ("min_matches", "10"),
    ]


def test_query_in_path_alone(tmp_path):
    client, requests, _ = make(tmp_path, [ok(HEROES)])
    client.get_json("v1/assets/heroes?only_active=true")
    assert requests[0].url.path == "/v1/assets/heroes"
    assert requests[0].url.params["only_active"] == "true"


def test_stream_keeps_query_in_path(tmp_path):
    client, requests, _ = make(tmp_path, [ok({})])
    with client.stream("/v1/matches/demo/live/query?match_id=42", params={"q": "x"}):
        pass
    assert requests[0].url.path == "/v1/matches/demo/live/query"
    assert dict(requests[0].url.params) == {"match_id": "42", "q": "x"}


def test_base_url_is_part_of_cache_key(tmp_path):
    seen = []
    transport = httpx.MockTransport(lambda r: seen.append(r) or ok(str(r.url.host)))
    a = DeadlockAPIClient(
        base_url="https://a.test", cache_dir=tmp_path, transport=transport
    )
    b = DeadlockAPIClient(
        base_url="https://b.test", cache_dir=tmp_path, transport=transport
    )
    assert a.get_json("/v1/x") == "a.test"
    assert b.get_json("/v1/x") == "b.test"
    assert a.get_json("/v1/x") == "a.test"
    assert len(seen) == 2


@pytest.mark.parametrize("payload", [None, [], {}])
def test_empty_and_null_payloads_are_cached(tmp_path, payload):
    client, requests, _ = make(tmp_path, [ok(payload)])
    assert client.get_json("/v1/x") == payload
    assert client.get_json("/v1/x") == payload
    assert len(requests) == 1


def test_negative_ttl_bypasses_cache(tmp_path):
    client, requests, _ = make(tmp_path, [ok(HEROES), ok(HEROES)])
    client.get_json("/v1/x", ttl_s=-1)
    client.get_json("/v1/x", ttl_s=-1)
    assert len(requests) == 2
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("", None),
        ("-5", 0.0),
        ("2.5", 2.5),
        ("nan", None),
        ("inf", None),
        ("-inf", None),
        ("soon", None),
        ("Sun Nov  6 08:49:37 1994", 10.0),  # asctime: no timezone, read as UTC
        ("Sun, 06 Nov 1994 08:49:37 GMT", 10.0),
    ],
)
def test_parse_retry_after(value, expected):
    now = datetime(1994, 11, 6, 8, 49, 27, tzinfo=timezone.utc).timestamp()
    assert parse_retry_after(value, now) == expected


def test_non_json_response_raises_and_is_not_cached(tmp_path):
    client, _, _ = make(tmp_path, [httpx.Response(200, text="<html>oops</html>")])
    with pytest.raises(DeadlockAPIError) as exc:
        client.get_json("/v1/x")
    assert exc.value.status_code == 200
    assert not list(tmp_path.iterdir())


def test_whitespace_api_key_sends_no_header(tmp_path):
    seen = []
    transport = httpx.MockTransport(lambda r: seen.append(r) or ok(1))
    with DeadlockAPIClient(
        base_url="https://api.test",
        api_key="   ",
        cache_dir=tmp_path,
        transport=transport,
    ) as c:
        c.get_json("/v1/x")
    assert "X-API-KEY" not in seen[0].headers


def test_max_retries_zero_and_negative(tmp_path):
    client, requests, fake = make(tmp_path, [httpx.Response(503)], max_retries=0)
    with pytest.raises(DeadlockAPIError) as exc:
        client.get_json("/v1/x")
    assert exc.value.status_code == 503
    assert len(requests) == 1 and fake.sleeps == []
    with pytest.raises(ValueError):
        DeadlockAPIClient(cache_dir=tmp_path, max_retries=-1)


def test_transport_error_url_is_full(tmp_path):
    client, _, _ = make(tmp_path, [httpx.ConnectError("down")], max_retries=0)
    with pytest.raises(DeadlockAPIError) as exc:
        client.get_json("/v1/x", params={"a": 1})
    assert exc.value.url == "https://api.test/v1/x?a=1"


def test_stream_default_timeout_has_no_read_limit(tmp_path):
    client, requests, _ = make(tmp_path, [ok({}), ok({})], timeout=12.0)
    with client.stream("/v1/live"):
        pass
    timeout = requests[0].extensions["timeout"]
    assert timeout["read"] is None
    assert timeout["connect"] == timeout["write"] == timeout["pool"] == 12.0
    with client.stream("/v1/live", timeout=5.0):
        pass
    assert requests[1].extensions["timeout"]["read"] == 5.0


def test_stream_raises_on_other_errors(tmp_path):
    client, _, _ = make(tmp_path, [httpx.Response(404), httpx.ConnectError("down")])
    with pytest.raises(DeadlockAPIError) as exc:
        with client.stream("/v1/live"):
            pass
    assert not isinstance(exc.value, RateLimitError)
    assert exc.value.status_code == 404
    with pytest.raises(DeadlockAPIError) as exc:
        with client.stream("/v1/live", params={"match_id": 1}):
            pass
    assert exc.value.status_code is None
    assert exc.value.url == "https://api.test/v1/live?match_id=1"
