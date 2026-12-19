"""Exercise the local API with a real asset loader and an offline upstream."""

from functools import partial
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from soulledger.api import DeadlockAPIClient
from soulledger.service import app as service


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    upgrade = {
        "type": "upgrade",
        "name": "Silencer",
        "item_slot_type": "weapon",
        "cost": 6400,
        "item_tier": 4,
    }
    catalog = {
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

    def respond(request):
        return httpx.Response(200, json=catalog[request.url.path])

    handler = Mock(side_effect=respond)
    monkeypatch.setattr(
        service,
        "DeadlockAPIClient",
        partial(
            DeadlockAPIClient,
            base_url="https://example.org",
            api_key="",
            cache_dir=tmp_path,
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
    assert spec["components"]["schemas"]["Slot"]["enum"] == [
        "Weapon",
        "Vitality",
        "Spirit",
    ]
