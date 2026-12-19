"""Exercise the local API with a real asset loader and an offline upstream."""

import json
from functools import partial
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from soulledger.api import DeadlockAPIClient
from soulledger.service import app as service


@pytest.fixture
def catalog():
    upgrade = {
        "type": "upgrade",
        "name": "Silencer",
        "item_slot_type": "weapon",
        "cost": 6400,
        "item_tier": 4,
    }
    return {
        "/v1/assets/heroes": [
            {"id": 2, "name": "Hidden", "disabled": True},
            {
                "id": 6,
                "name": "Abrams",
                "player_selectable": True,
                "images": {
                    "icon_image_small": "icon.png",
                    "icon_hero_card": "card.png",
                },
            },
        ],
        "/v1/assets/items": [
            {**upgrade, "id": 1, "shopable": True, "shop_image": "shop.png"},
            {**upgrade, "id": 4_000_000_000, "shopable": False},
            {"type": "ability"},
        ],
        "/v1/assets/build-tags": [],
    }


@pytest.fixture
def clock():
    return Mock(return_value=0)


@pytest.fixture
def upstream(tmp_path, monkeypatch, catalog, clock):
    monkeypatch.delenv("SOULLEDGER_REFRESH_ASSETS", raising=False)
    monkeypatch.delenv("DLWIN_REFRESH_ASSETS", raising=False)

    def respond(request):
        return httpx.Response(200, content=json.dumps(catalog[request.url.path]))

    handler = Mock(side_effect=respond)
    monkeypatch.setattr(
        service,
        "DeadlockAPIClient",
        partial(
            DeadlockAPIClient,
            base_url="https://example.org",
            api_key="",
            cache_dir=tmp_path,
            clock=clock,
            transport=httpx.MockTransport(handler),
        ),
    )
    return handler


def test_catalog_loaded_once(upstream, monkeypatch):
    load = Mock(wraps=service.load_assets)
    monkeypatch.setattr(service, "load_assets", load)
    with TestClient(service.app) as client:
        assert client.get("/health").json() == {"status": "ok", "assets_loaded": True}
        assert client.get("/heroes").json() == [
            {
                "id": 6,
                "name": "Abrams",
                "selectable": True,
                "icon_url": "icon.png",
                "image_url": "card.png",
            },
            {
                "id": 2,
                "name": "Hidden",
                "selectable": False,
                "icon_url": None,
                "image_url": None,
            },
        ]
        item = {"name": "Silencer", "slot": "Weapon", "tier": 4, "cost": 6400}
        assert client.get("/items").json() == [
            {**item, "id": 1, "shopable": True, "image_url": "shop.png"},
            {**item, "id": 4_000_000_000, "shopable": False, "image_url": None},
        ]
        assert client.get("/heroes").status_code == 200
        load.assert_called_once()


def test_offline_restart_uses_disk_cache(upstream):
    with TestClient(service.app) as client:
        heroes = client.get("/heroes").json()
        items = client.get("/items").json()
    upstream.reset_mock()
    upstream.side_effect = httpx.ConnectError("offline")
    with TestClient(service.app) as client:
        assert client.get("/health").json()["assets_loaded"]
        assert client.get("/heroes").json() == heroes
        assert client.get("/items").json() == items
        upstream.assert_not_called()


def test_offline_without_cache(upstream):
    upstream.side_effect = httpx.ConnectError("private upstream details")
    with TestClient(service.app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "degraded", "assets_loaded": False}
        for path in ("/heroes", "/items"):
            response = client.get(path)
            assert response.status_code == 503
            assert "restart" in response.json()["detail"]
            assert "private upstream details" not in response.text
        upstream.assert_called_once()


@pytest.mark.parametrize(
    "path,bad",
    [
        ("heroes", None),
        ("heroes", []),
        ("heroes", {"error": "maintenance"}),
        ("heroes", [{"id": 1}]),
        ("heroes", [{"id": True, "name": "Abrams"}]),
        ("heroes", [{"id": 1, "name": "Abrams", "images": {"icon_hero_card": 42}}]),
        ("items", [None]),
        ("items", [{"type": "ability"}]),
        ("build-tags", [{"id": 1}]),
    ],
)
def test_bad_first_response_recovers_on_restart(
    upstream, catalog, path, bad, caplog, tmp_path
):
    key = f"/v1/assets/{path}"
    good = catalog[key]
    catalog[key] = bad
    with TestClient(service.app) as client:
        assert client.get("/health").json()["status"] == "degraded"
        assert client.get("/heroes").status_code == 503
        assert client.get("/items").status_code == 503
    assert "Could not load game assets" in caplog.text
    assert all(json.loads(f.read_text())["url"] != key for f in tmp_path.glob("*.json"))
    catalog[key] = good
    with TestClient(service.app) as client:
        assert client.get("/health").json()["status"] == "ok"


@pytest.mark.parametrize(
    "change",
    [
        {"item_slot_type": "unknown"},
        {"item_slot_type": None},
        {"cost": None},
        {"cost": "6400"},
        {"item_tier": False},
        {"shopable": "false"},
    ],
)
def test_wrong_item_fields_degrade_service(upstream, catalog, change):
    catalog["/v1/assets/items"][0].update(change)
    with TestClient(service.app) as client:
        assert not client.get("/health").json()["assets_loaded"]
        assert client.get("/items").status_code == 503


def test_bad_legacy_cache_is_replaced_even_when_fresh(upstream, catalog):
    path = "/v1/assets/heroes"
    good = catalog[path]
    catalog[path] = None
    # Simulate the previous version, which cached any valid JSON.
    with service.DeadlockAPIClient() as api:
        assert api.get_json(path) is None
    catalog[path] = good
    with TestClient(service.app) as client:
        assert client.get("/heroes").status_code == 200
    upstream.reset_mock()
    with TestClient(service.app) as client:
        assert client.get("/health").json()["assets_loaded"]
        upstream.assert_not_called()


def test_refresh_at_24_hours_and_force_after_patch(
    upstream, catalog, clock, monkeypatch
):
    with TestClient(service.app) as client:
        assert client.get("/items").json()[0]["cost"] == 6400
    catalog["/v1/assets/items"][0]["cost"] = 6000
    clock.return_value = 86_399
    with TestClient(service.app) as client:
        assert client.get("/items").json()[0]["cost"] == 6400
    clock.return_value = 86_400
    with TestClient(service.app) as client:
        assert client.get("/items").json()[0]["cost"] == 6000
    catalog["/v1/assets/heroes"].append({"id": 9, "name": "New hero"})
    monkeypatch.setenv("SOULLEDGER_REFRESH_ASSETS", "1")
    with TestClient(service.app) as client:
        assert len(client.get("/heroes").json()) == 3
    monkeypatch.delenv("SOULLEDGER_REFRESH_ASSETS")
    upstream.reset_mock()
    with TestClient(service.app) as client:
        assert len(client.get("/heroes").json()) == 3
        upstream.assert_not_called()


def test_failed_refresh_preserves_last_good_copy(upstream, catalog, clock, caplog):
    with TestClient(service.app) as client:
        items = client.get("/items").json()
    clock.return_value = 90_000
    catalog["/v1/assets/items"][0]["cost"] = None
    with TestClient(service.app) as client:
        assert client.get("/health").json()["status"] == "ok"
        assert client.get("/items").json() == items
    assert "Refresh failed for /v1/assets/items" in caplog.text
    respond = upstream.side_effect
    upstream.side_effect = httpx.ConnectError("offline")
    with TestClient(service.app) as client:
        assert client.get("/items").json() == items
    upstream.side_effect = respond
    catalog["/v1/assets/items"][0]["cost"] = 6000
    with TestClient(service.app) as client:
        assert client.get("/items").json()[0]["cost"] == 6000


def test_openapi_response_models(upstream):
    with TestClient(service.app) as client:
        spec = client.get("/openapi.json").json()

    def schema(path, status):
        response = spec["paths"][path]["get"]["responses"][status]
        return response["content"]["application/json"]["schema"]

    assert schema("/health", "200")["$ref"] == "#/components/schemas/Health"
    for path, model in (("/heroes", "Hero"), ("/items", "Item")):
        success = schema(path, "200")
        assert success["type"] == "array"
        assert success["items"]["$ref"] == f"#/components/schemas/{model}"
        assert schema(path, "503")["$ref"] == "#/components/schemas/AssetsUnavailable"
        fields = spec["components"]["schemas"][model]["properties"]
        for key in ("image_url", "icon_url") if model == "Hero" else ("image_url",):
            assert {option["type"] for option in fields[key]["anyOf"]} == {
                "string",
                "null",
            }
    assert spec["components"]["schemas"]["Slot"]["enum"] == [
        "Weapon",
        "Vitality",
        "Spirit",
    ]
