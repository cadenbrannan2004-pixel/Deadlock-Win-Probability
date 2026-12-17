"""Exercise the real cache with small fixtures matching the assets endpoints."""

from pathlib import Path
from unittest.mock import Mock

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


HERO = {"id": 1, "name": "Infernus", "player_selectable": True}
TAG = {"id": 1052421347, "label": "For New Players"}


@pytest.fixture
def responses():
    return {
        "/v1/assets/heroes": [
            {**HERO, "images": {"icon_hero_card_webp": CARD, "icon_image_small": ICON}}
        ],
        "/v1/assets/items": [
            UPGRADE,
            LEGACY,
            {"type": "ability"},
            {"type": "weapon"},
            {},
        ],
        "/v1/assets/build-tags": [{**TAG, "icon": ICON}],
    }


@pytest.fixture
def clock():
    return Mock(return_value=0)


@pytest.fixture
def client(tmp_path, responses, clock):
    def respond(request):
        return httpx.Response(200, json=responses[request.url.path])

    with DeadlockAPIClient(
        cache_dir=tmp_path, transport=httpx.MockTransport(respond), clock=clock
    ) as api:
        yield api


def test_cache_ttl(client, responses, clock):
    load_assets(client, ttl_s=60)
    for rows in responses.values():
        rows.clear()
    clock.return_value = 59
    fresh = load_assets(client, ttl_s=60)
    assert fresh.heroes.by_id and fresh.items.by_id and fresh.build_tags.by_id
    clock.return_value = 61
    stale = load_assets(client, ttl_s=60)
    assert not (stale.heroes.by_id or stale.items.by_id or stale.build_tags.by_id)


@pytest.mark.parametrize(
    "table,expected",
    [
        ("heroes", Hero(1, "Infernus", CARD, ICON, True)),
        ("items", Item(1113837674, "Silencer", Slot.WEAPON, 6400, 4, SHOP, True)),
        ("build_tags", BuildTag(1052421347, "For New Players", ICON)),
    ],
)
def test_offline_lookups(client, tmp_path, table, expected):
    def offline(request):
        pytest.fail(f"Unexpected cache miss: {request.url}")

    load_assets(client)
    with DeadlockAPIClient(
        cache_dir=tmp_path, transport=httpx.MockTransport(offline)
    ) as api:
        rows = getattr(load_assets(api), table)
    assert rows.by_id[expected.id] == rows.by_name(expected.name.swapcase()) == expected
    with pytest.raises(KeyError):
        rows.by_id[-1]
    with pytest.raises(KeyError):
        rows.by_name("Missing")


@pytest.mark.parametrize(
    "extra,portrait,icon",
    [
        ({}, None, None),
        ({"images": None}, None, None),
        (
            {
                "images": {
                    "icon_hero_card": CARD,
                    "icon_image_small_webp": SHOP,
                    "icon_image_small": ICON,
                }
            },
            CARD,
            SHOP,
        ),
    ],
)
def test_hero_images(client, responses, extra, portrait, icon):
    responses["/v1/assets/heroes"] = [{**HERO, **extra}]
    assert load_assets(client).heroes.by_id[1] == Hero(
        1, "Infernus", portrait, icon, True
    )


@pytest.mark.parametrize("extra", [{}, {"icon": None}])
def test_missing_tag_icon(client, responses, extra):
    responses["/v1/assets/build-tags"] = [{**TAG, **extra}]
    assert load_assets(client).build_tags.by_id[TAG["id"]].icon_url is None


@pytest.mark.parametrize(
    "tier,cost,slot,art,expected",
    [
        (1, 800, Slot.VITALITY, {"shop_image": SHOP, "image_webp": CARD}, SHOP),
        (2, 1600, Slot.SPIRIT, {"image_webp": CARD, "image": ICON}, CARD),
        (3, 3200, Slot.WEAPON, {"image": ICON}, ICON),
        (4, 6400, Slot.WEAPON, {"shop_image_webp": SHOP, "shop_image": ICON}, SHOP),
        (5, 9999, Slot.SPIRIT, {}, None),
    ],
)
def test_upgrade_fields(client, responses, tier, cost, slot, art, expected):
    responses["/v1/assets/items"] = [
        {
            "type": "upgrade",
            "id": 10,
            "name": "Test",
            "item_slot_type": slot.value.lower(),
            "item_tier": tier,
            "cost": cost,
            **art,
        }
    ]
    item = load_assets(client).items.by_id[10]
    assert item.slot is slot
    assert (item.tier, item.cost, item.image_url) == (tier, cost, expected)
    assert item.shopable is False


def test_unknown_slot(client, responses):
    responses["/v1/assets/items"] = [{**UPGRADE, "item_slot_type": "unknown"}]
    with pytest.raises(ValueError, match="Unknown"):
        load_assets(client)


@pytest.mark.parametrize("legacy_first", [True, False])
def test_shop_item_wins(client, responses, legacy_first):
    if legacy_first:
        responses["/v1/assets/items"].reverse()
    items = load_assets(client).items
    assert items.by_id.keys() == {1113837674, 4000000000}
    assert items.by_name("Silencer").id == 1113837674
    assert items.by_id[4000000000].shopable is False


def test_live_upgrade_ids(client, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from probe_live_api import item_ids

    items = load_assets(client).items
    ids = item_ids(["6ad0634201000000", "00286bee02000000"])
    assert [items.by_id[key].id for key in ids] == [1113837674, 4000000000]


def test_hero_selection(client, responses):
    responses["/v1/assets/heroes"] = [
        {"id": 1, "name": "Violet", "player_selectable": True, "in_development": True},
        {"id": 2, "name": "Disabled", "player_selectable": True, "disabled": True},
        {"id": 3, "name": "Hidden", "player_selectable": False},
        {"id": 4, "name": "Unknown"},
    ]
    heroes = load_assets(client).heroes
    assert [hero.name for hero in heroes.values()] == [
        "Disabled",
        "Hidden",
        "Unknown",
        "Violet",
    ]
    assert [hero.name for hero in heroes.values() if hero.selectable] == ["Violet"]
