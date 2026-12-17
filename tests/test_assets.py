"""Exercise the real cache with small fixtures matching the assets endpoints."""

import httpx
import pytest

from soulledger.api import DeadlockAPIClient
from soulledger.assets import BuildTag, Hero, Item, Slot, load_assets

ICON = "https://example.org/icon.png"
CARD = "https://example.org/card.webp"
SHOP = "https://example.org/shop.webp"
UPGRADE = {
    "type": "upgrade",
    "id": 1113837674,
    "name": "Silencer",
    "item_slot_type": "weapon",
    "cost": 6400,
    "item_tier": 4,
    "image": ICON,
    "shop_image_webp": SHOP,
    "shopable": True,
}
LEGACY = {**UPGRADE, "id": 4000000000, "shopable": False, "shop_image_webp": None}


def fixture_response(request):
    return httpx.Response(
        200,
        json={
            "/v1/assets/heroes": [
                {
                    "id": 1,
                    "name": "Infernus",
                    "images": {"icon_hero_card_webp": CARD, "icon_image_small": ICON},
                },
                {"id": 2, "name": "Placeholder", "images": {}},
            ],
            "/v1/assets/items": [
                {"type": "ability", "id": 8},
                {"type": "weapon", "id": 9},
                UPGRADE,
                LEGACY,
                {**UPGRADE, "id": 10, "name": "Shield", "item_slot_type": "vitality"},
                {**UPGRADE, "id": 11, "name": "Burst", "item_slot_type": "spirit"},
            ],
            "/v1/assets/build-tags": [
                {"id": 1052421347, "label": "For New Players", "icon": ICON}
            ],
        }[request.url.path],
    )


def test_offline_lookups(tmp_path):
    def offline(request):
        pytest.fail(f"Unexpected cache miss: {request.url}")

    with DeadlockAPIClient(
        cache_dir=tmp_path,
        transport=httpx.MockTransport(fixture_response),
        clock=lambda: 0,
    ) as client:
        load_assets(client)
    with DeadlockAPIClient(
        cache_dir=tmp_path, transport=httpx.MockTransport(offline)
    ) as client:
        assets = load_assets(client)

    assert (
        assets.heroes.by_id[1]
        == assets.heroes.by_name("INfernus")
        == Hero(1, "Infernus", CARD, ICON)
    )
    assert assets.heroes.by_id[2] == Hero(2, "Placeholder", None, None)
    assert (
        assets.build_tags.by_id[1052421347]
        == assets.build_tags.by_name("for new players")
        == BuildTag(1052421347, "For New Players", ICON)
    )
    assert assets.items.by_id.keys() == {1113837674, 4000000000, 10, 11}
    assert (
        assets.items.by_id[1113837674]
        == assets.items.by_name("SILENCER")
        == Item(1113837674, "Silencer", Slot.WEAPON, 6400, 4, SHOP, True)
    )
    assert assets.items.by_id[4000000000].image_url == ICON
    assert not assets.items.by_id[4000000000].shopable
    assert assets.items.by_id[10].slot == "Vitality"
    assert assets.items.by_id[11].slot == "Spirit"
    with pytest.raises(KeyError):
        assets.items.by_name("Missing")


def test_shop_item_wins_even_if_listed_last(tmp_path):
    def response(request):
        if request.url.path == "/v1/assets/items":
            return httpx.Response(200, json=[LEGACY, UPGRADE])
        return fixture_response(request)

    with DeadlockAPIClient(
        cache_dir=tmp_path, transport=httpx.MockTransport(response)
    ) as client:
        assert load_assets(client).items.by_name("Silencer").shopable
