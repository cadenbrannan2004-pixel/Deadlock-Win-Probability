"""Typed game assets backed by the REST client's disk cache."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Generic, TypeVar

from soulledger.api import DeadlockAPIClient


@dataclass(frozen=True)
class Hero:
    id: int
    name: str
    image_url: str | None
    icon_url: str | None
    selectable: bool


class Slot(StrEnum):
    WEAPON = "Weapon"
    VITALITY = "Vitality"
    SPIRIT = "Spirit"


@dataclass(frozen=True)
class Item:
    id: int
    name: str
    slot: Slot
    cost: int
    tier: int
    image_url: str | None
    shopable: bool


@dataclass(frozen=True)
class BuildTag:
    id: int
    name: str
    icon_url: str | None


T = TypeVar("T", Hero, Item, BuildTag)


class AssetTable(Generic[T]):
    def __init__(self, rows: Iterable[T]):
        self.by_id: dict[int, T] = {}
        self._names: dict[str, T] = {}
        for row in rows:
            self.by_id[row.id] = row
            key = row.name.casefold()
            # Silencer has both a shop and a non-shop id. Keep both by id.
            if key not in self._names or (isinstance(row, Item) and row.shopable):
                self._names[key] = row

    def values(self) -> list[T]:
        """Return all rows sorted by display name, ignoring case."""
        return sorted(self.by_id.values(), key=lambda row: row.name.casefold())

    def by_name(self, name: str) -> T:
        """Look up a display name, raising KeyError for unknown names."""
        return self._names[name.casefold()]


@dataclass(frozen=True)
class GameAssets:
    heroes: AssetTable[Hero]
    items: AssetTable[Item]
    build_tags: AssetTable[BuildTag]


def _hero(row: dict[str, Any]) -> Hero:
    images = row.get("images") or {}
    return Hero(
        row["id"],
        row["name"],
        images.get("icon_hero_card_webp") or images.get("icon_hero_card"),
        images.get("icon_image_small_webp") or images.get("icon_image_small"),
        selectable=bool(row.get("player_selectable")) and not row.get("disabled"),
    )


def _item(row: dict[str, Any]) -> Item:
    return Item(
        id=row["id"],
        name=row["name"],
        slot=Slot(row["item_slot_type"].title()),
        cost=row["cost"],
        tier=row["item_tier"],
        image_url=row.get("shop_image_webp")
        or row.get("shop_image")
        or row.get("image_webp")
        or row.get("image"),
        shopable=bool(row.get("shopable", False)),
    )


def load_assets(client: DeadlockAPIClient, *, ttl_s: float | None = None) -> GameAssets:
    """Reuse cached responses indefinitely by default. Pass a positive TTL to refresh stale data."""
    heroes = client.get_json("/v1/assets/heroes", ttl_s=ttl_s)
    items = client.get_json("/v1/assets/items", ttl_s=ttl_s)
    tags = client.get_json("/v1/assets/build-tags", ttl_s=ttl_s)
    return GameAssets(
        heroes=AssetTable(_hero(row) for row in heroes),
        items=AssetTable(_item(row) for row in items if row.get("type") == "upgrade"),
        build_tags=AssetTable(
            BuildTag(row["id"], row["label"], row.get("icon")) for row in tags
        ),
    )
