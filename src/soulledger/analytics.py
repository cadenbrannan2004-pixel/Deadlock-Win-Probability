"""Cached matchup, purchase and community build data from the Deadlock API."""

import time
from collections.abc import Iterable
from dataclasses import dataclass, fields
from typing import Any, Literal, TypeVar

from soulledger.api import DEFAULT_TTL_S, DeadlockAPIClient, DeadlockAPIError

DAY = 86400
GameMode = Literal["normal", "street_brawl"]


@dataclass(frozen=True)
class Filters:
    """Unix seconds and average badge bounds. Anchor historical queries at their end."""

    min_unix_timestamp: int | None = None
    max_unix_timestamp: int | None = None
    min_average_badge: int | None = None
    max_average_badge: int | None = None

    def params(self) -> dict[str, int | None]:
        start = self.min_unix_timestamp
        if start is None:
            end = self.max_unix_timestamp
            if end is None:
                end = int(time.time())
            # One stable cache key per UTC day, including for the whole-day WPA API.
            start = (end // DAY - 14) * DAY
        return {
            "min_unix_timestamp": start,
            "max_unix_timestamp": self.max_unix_timestamp,
            "min_average_badge": self.min_average_badge,
            "max_average_badge": self.max_average_badge,
        }


@dataclass(frozen=True)
class HeroCounterStats:
    hero_id: int
    enemy_hero_id: int
    wins: int
    matches_played: int


@dataclass(frozen=True)
class HeroSynergyStats:
    hero_id1: int
    hero_id2: int
    wins: int
    matches_played: int


@dataclass(frozen=True)
class ItemWpaStats:
    item_id: int
    wpa: float
    wpa_low: float
    wpa_high: float
    grade: str
    purchases: int
    effective_purchases: float
    standard_error: float


@dataclass(frozen=True)
class HeroBuildStats:
    hero_id: int
    hero_build_id: int
    wins: int
    losses: int
    matches: int
    players: int


@dataclass(frozen=True)
class ItemGroup:
    name: str
    optional: bool
    item_ids: tuple[int, ...]


@dataclass(frozen=True)
class Build:
    hero_build_id: int
    hero_id: int
    name: str
    author_account_id: int
    version: int
    num_favorites: int | None
    num_weekly_favorites: int | None
    ability_order: tuple[int, ...]
    item_path: tuple[ItemGroup, ...]


T = TypeVar("T", HeroCounterStats, HeroSynergyStats, ItemWpaStats, HeroBuildStats)


def _stats(
    client: DeadlockAPIClient,
    endpoint: str,
    model: type[T],
    filters: Filters,
    ttl_s: float | None,
    **params: Any,
) -> list[T]:
    rows = client.get_json(
        f"/v1/analytics/{endpoint}", params={**filters.params(), **params}, ttl_s=ttl_s
    )
    # Performance totals can be large. Retain just the fields used by the model.
    names = [field.name for field in fields(model)]
    return [model(**{name: row[name] for name in names}) for row in rows]


def _ids(values: Iterable[int]) -> str:
    joined = ",".join(map(str, sorted(set(values))))
    if not joined:
        raise ValueError("Expected at least one hero ID")
    return joined


def hero_counter_stats(
    client: DeadlockAPIClient,
    *,
    filters: Filters = Filters(),
    game_mode: GameMode = "normal",
    min_matches: int = 20,
    same_lane_filter: bool = False,
    ttl_s: float | None = DEFAULT_TTL_S,
) -> list[HeroCounterStats]:
    return _stats(
        client,
        "hero-counter-stats",
        HeroCounterStats,
        filters,
        ttl_s,
        game_mode=game_mode,
        min_matches=min_matches,
        same_lane_filter=same_lane_filter,
    )


def hero_synergy_stats(
    client: DeadlockAPIClient,
    *,
    filters: Filters = Filters(),
    game_mode: GameMode = "normal",
    min_matches: int = 20,
    same_lane_filter: bool = False,
    ttl_s: float | None = DEFAULT_TTL_S,
) -> list[HeroSynergyStats]:
    return _stats(
        client,
        "hero-synergy-stats",
        HeroSynergyStats,
        filters,
        ttl_s,
        game_mode=game_mode,
        min_matches=min_matches,
        same_lane_filter=same_lane_filter,
    )


def item_wpa_stats(
    client: DeadlockAPIClient,
    *,
    hero_ids: Iterable[int] | None = None,
    filters: Filters = Filters(),
    min_purchases: int = 20,
    ttl_s: float | None = DEFAULT_TTL_S,
) -> list[ItemWpaStats] | None:
    """Experimental WPA in percentage points. None means the endpoint is unavailable."""
    try:
        return _stats(
            client,
            "item-wpa-stats",
            ItemWpaStats,
            filters,
            ttl_s,
            hero_ids=_ids(hero_ids) if hero_ids is not None else None,
            min_purchases=min_purchases,
        )
    except DeadlockAPIError as exc:
        if exc.status_code in (404, 410):
            return None
        raise


def hero_build_stats(
    client: DeadlockAPIClient,
    hero_ids: Iterable[int],
    *,
    filters: Filters = Filters(),
    game_mode: GameMode = "normal",
    min_matches: int = 20,
    ttl_s: float | None = DEFAULT_TTL_S,
) -> list[HeroBuildStats]:
    return _stats(
        client,
        "hero-build-stats",
        HeroBuildStats,
        filters,
        ttl_s,
        hero_ids=_ids(hero_ids),
        game_mode=game_mode,
        min_matches=min_matches,
    )


def _build(row: dict[str, Any]) -> Build:
    hero = row["hero_build"]
    details = hero["details"]
    order = details.get("ability_order") or {}
    return Build(
        hero_build_id=hero["hero_build_id"],
        hero_id=hero["hero_id"],
        name=hero["name"],
        author_account_id=hero["author_account_id"],
        version=hero["version"],
        num_favorites=row.get("num_favorites"),
        num_weekly_favorites=row.get("num_weekly_favorites"),
        ability_order=tuple(
            change["ability_id"] for change in order.get("currency_changes") or []
        ),
        item_path=tuple(
            ItemGroup(
                group["name"],
                bool(group.get("optional")),
                tuple(mod["ability_id"] for mod in group.get("mods") or []),
            )
            for group in details["mod_categories"]
        ),
    )


def builds(
    client: DeadlockAPIClient,
    *,
    hero_id: int | None = None,
    build_id: int | None = None,
    start: int = 0,
    limit: int = 100,
    ttl_s: float | None = DEFAULT_TTL_S,
) -> list[Build]:
    """Latest build versions, ranked by weekly favorites."""
    rows = client.get_json(
        "/v1/builds",
        params={
            "hero_id": hero_id,
            "build_id": build_id,
            "start": start,
            "limit": limit,
            "only_latest": True,
            "sort_by": "weekly_favorites",
            "sort_direction": "desc",
        },
        ttl_s=ttl_s,
    )
    return [_build(row) for row in rows]
