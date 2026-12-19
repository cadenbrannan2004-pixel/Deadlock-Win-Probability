"""Typed game assets backed by the REST client's disk cache."""

from collections.abc import Callable, Iterable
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


def _field(row: dict, key: str, kind: type, default=None) -> Any:
    value = row.get(key, default)
    # JSON booleans are also instances of int in Python.
    if type(value) is not kind:
        raise ValueError(f"Expected {kind.__name__} for {key}")
    return value


def _image(row: dict, *keys: str) -> str | None:
    for key in keys:
        url = row.get(key)
        if url is not None and not isinstance(url, str):
            raise ValueError(f"Expected a URL or null for {key}")
        if url:
            return url
    return None


def _hero(row: dict[str, Any]) -> Hero:
    images = row.get("images")
    if images is not None and not isinstance(images, dict):
        raise ValueError("Expected an object or null for images")
    return Hero(
        _field(row, "id", int),
        _field(row, "name", str),
        _image(images or {}, "icon_hero_card_webp", "icon_hero_card"),
        _image(images or {}, "icon_image_small_webp", "icon_image_small"),
        selectable=_field(row, "player_selectable", bool, False)
        and not _field(row, "disabled", bool, False),
    )


def _item(row: dict[str, Any]) -> Item | None:
    if row.get("type") != "upgrade":
        return None
    return Item(
        id=_field(row, "id", int),
        name=_field(row, "name", str),
        slot=Slot(_field(row, "item_slot_type", str).title()),
        cost=_field(row, "cost", int),
        tier=_field(row, "item_tier", int),
        image_url=_image(row, "shop_image_webp", "shop_image", "image_webp", "image"),
        shopable=_field(row, "shopable", bool, False),
    )


def _tag(row: dict[str, Any]) -> BuildTag:
    return BuildTag(
        _field(row, "id", int), _field(row, "label", str), _image(row, "icon")
    )


def load_assets(
    client: DeadlockAPIClient,
    *,
    ttl_s: float | None = None,
    force_refresh: bool = False,
    stale_if_error: bool = False,
    require_catalog: bool = False,
) -> GameAssets:
    """Reuse valid cached responses indefinitely by default.

    require_catalog rejects empty hero or upgrade lists before caching them.
    """

    def table(name: str, parse_row: Callable[[dict], T | None]) -> AssetTable[T]:
        def parse(rows: Any) -> AssetTable[T]:
            if not isinstance(rows, list) or not all(
                isinstance(row, dict) for row in rows
            ):
                raise ValueError(f"Expected a list of objects for {name}")
            result = AssetTable(
                asset for row in rows if (asset := parse_row(row)) is not None
            )
            if require_catalog and name != "build-tags" and not result.by_id:
                raise ValueError(f"Empty {name} catalog")
            return result

        return client.get_json(
            f"/v1/assets/{name}",
            ttl_s=ttl_s,
            parse=parse,
            force_refresh=force_refresh,
            stale_if_error=stale_if_error,
        )

    return GameAssets(
        heroes=table("heroes", _hero),
        items=table("items", _item),
        build_tags=table("build-tags", _tag),
    )
