"""Team-0 features from a point-in-time state and pre-match reference data."""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import combinations, product
from pathlib import Path
from statistics import fmean
from types import MappingProxyType

from soulledger import analytics
from soulledger.api import DeadlockAPIClient
from soulledger.assets import GameAssets, Item
from soulledger.timeline import TEAMS, MatchState, PlayerState

# Claim time is unknown. Enabling this leaks future information.
CREDIT_MID_BOSS_CLAIM_AT_KILL = False

Rates = Mapping[tuple[int, int], float]
PairCounts = Mapping[tuple[int, int], int]
HeroRates = Mapping[int, float]
Vector = dict[str, int | float | None]
OBJECTIVES = {
    "Tier1Lane": "guardians",
    "Tier2Lane": "walkers",
    "BarrackBossLane": "barracks",
    "TitanShieldGenerator": "shrines",
    "Titan": "titans",
    "MidBoss": "mid_boss",
}


@dataclass(frozen=True)
class Priors:
    window_end: int  # Inclusive Unix second.
    counters: Rates
    synergy: Rates
    items: Mapping[int, Item]
    hero_ids: tuple[int, ...]
    counter_matches: PairCounts = field(default_factory=dict)
    hero_win_rates: HeroRates = field(default_factory=dict)
    other_win_rates: Rates = field(default_factory=dict)  # (hero, excluded opponent)


@dataclass
class _RateEntry:
    values: tuple[Rates, Rates, PairCounts, HeroRates, Rates] | None = None


@lru_cache(maxsize=16)
def _rates(base_url: str, cache_dir: Path, midnight: int) -> _RateEntry:
    # Only the data source and day persist. The caller supplies a client on a miss.
    return _RateEntry()


def _fetch_rates(
    client: DeadlockAPIClient, midnight: int
) -> tuple[Rates, Rates, PairCounts, HeroRates, Rates]:
    filters = analytics.Filters(
        min_unix_timestamp=midnight - 14 * analytics.DAY,
        max_unix_timestamp=midnight - 1,
    )
    counters = {}
    counts = {}
    wins: Counter[int] = Counter()
    games: Counter[int] = Counter()
    for row in analytics.hero_counter_stats(
        client, filters=filters, same_lane_filter=False, ttl_s=None
    ):
        if row.matches_played:
            pair = (row.hero_id, row.enemy_hero_id)
            counters[pair] = row.wins / row.matches_played
            counts[pair] = row.matches_played
            # Each hero's appearances are repeated across its opponents.
            wins[row.hero_id] += row.wins
            games[row.hero_id] += row.matches_played
    # Remove the focal pair from each hero's baseline once per prior window.
    other_win_rates = {
        (h, opponent): (wins[h] - counters[h, opponent] * n) / (games[h] - n)
        for (h, opponent), n in counts.items()
        if games[h] > n
    }
    synergy = {
        (min(r.hero_id1, r.hero_id2), max(r.hero_id1, r.hero_id2)): r.wins
        / r.matches_played
        for r in analytics.hero_synergy_stats(client, filters=filters, ttl_s=None)
        if r.matches_played
    }
    return (
        MappingProxyType(counters),
        MappingProxyType(synergy),
        MappingProxyType(counts),
        MappingProxyType({h: wins[h] / n for h, n in games.items()}),
        MappingProxyType(other_win_rates),
    )


def build_priors(client: DeadlockAPIClient, cutoff: int, assets: GameAssets) -> Priors:
    """Use the 14 complete UTC days before cutoff's date and the patch's catalog."""
    midnight = cutoff // analytics.DAY * analytics.DAY
    entry = _rates(client.base_url, client.cache_dir.resolve(), midnight)
    if entry.values is None:
        entry.values = _fetch_rates(client, midnight)
    hero_ids = tuple(sorted(h.id for h in assets.heroes.by_id.values() if h.selectable))
    counters, synergy, counts, hero_win_rates, other_win_rates = entry.values
    return Priors(
        midnight - 1,
        counters,
        synergy,
        assets.items.by_id,
        hero_ids,
        counts,
        hero_win_rates,
        other_win_rates,
    )


def item_souls(held: Iterable[Item]) -> int:
    """Sum catalog prices without treating the tier 5 placeholder as a price."""
    return sum(item.cost for item in held if not (item.tier == 5 and item.cost == 9999))


def _mean(rates: Rates, pairs: Iterable[tuple[int, int]]) -> float | None:
    values = [rates[pair] for pair in pairs if pair in rates]
    return fmean(values) if values else None


def _difference(left: int | None, right: int | None) -> int | None:
    return None if left is None or right is None else left - right


def _objective_counts(match_state: MatchState) -> Counter[tuple[str, str]]:
    objectives: Counter[tuple[str, str]] = Counter()
    for team in match_state.teams:
        for event in team.destroyed:
            if event.destroyed_at > match_state.time_s:
                raise ValueError("Future objective")
            if event.name == "Core":
                continue
            credit = team.team
            if event.name == "MidBoss" and CREDIT_MID_BOSS_CLAIM_AT_KILL:
                credit = event.claimed_by or credit
            kind = OBJECTIVES[event.name.rstrip("0123456789")]
            objectives[credit, kind] += 1
    return objectives


def _team_totals(side: list[PlayerState]) -> dict[str, int | None]:
    sampled = {
        "cs": "creep_kills",
        "denies": "denies",
        "level": "level",
        "assists": "assists",
    }
    kills = sum(p.kills for p in side)
    deaths = sum(p.deaths for p in side)
    sums: dict[str, int | None] = {
        "kills": kills,
        "deaths": deaths,
        "kd": kills - deaths,
    }
    for name, attr in sampled.items():
        values = [getattr(p.stats, attr) for p in side if p.stats is not None]
        sums[name] = sum(values) if len(values) == 6 and None not in values else None
    return sums


def snapshot(match_state: MatchState, t: int, priors: Priors) -> Vector:
    """Build one stable, flat row. All signed differences are Team0 minus Team1."""
    if t < 0 or t != match_state.time_s:
        raise ValueError("Snapshot time must match the supplied state")
    if priors.window_end >= match_state.start_time:
        raise ValueError("Prior window must close before match start")
    teams = {team.team: team for team in match_state.teams}
    players = [
        sorted((p for p in match_state.players if p.team == team), key=lambda p: p.slot)
        for team in TEAMS
    ]
    if any(len(side) != 6 for side in players) or set(teams) != set(TEAMS):
        raise ValueError("Expected two teams of six")
    heroes = [[p.hero_id for p in side] for side in players]
    out: Vector = {
        "time_s": t,
        "counter_rate": _mean(priors.counters, product(*heroes)),
    }
    sides = {
        hero: sign
        for sign, roster in zip((1, -1), heroes, strict=True)
        for hero in roster
    }
    if unknown := sides.keys() - set(priors.hero_ids):
        raise ValueError(f"Roster heroes missing from catalog: {sorted(unknown)}")
    for hero in priors.hero_ids:
        out[f"hero_{hero}"] = sides.get(hero, 0)
    objectives = _objective_counts(match_state)
    totals: list[dict[str, int | None]] = []
    at_sample = True
    for i, side in enumerate(players):
        prefix = f"team{i}_"
        out[prefix + "synergy_rate"] = _mean(
            priors.synergy, combinations(sorted(heroes[i]), 2)
        )
        for j, p in enumerate(side, 1):
            age = None if p.stats is None else t - p.stats.sampled_at
            if age is not None and age < 0:
                raise ValueError("Future stat sample")
            out[f"{prefix}sample_age_s_{j}"] = age
            at_sample &= age == 0

        out[prefix + "net_worth"] = teams[TEAMS[i]].net_worth
        sums = _team_totals(side)
        totals.append(sums)
        for name, value in sums.items():
            out[prefix + name] = value
        for kind in OBJECTIVES.values():
            out[prefix + kind] = objectives[TEAMS[i], kind]

        held = [priors.items[item_id] for p in side for item_id in p.items]
        counts = Counter(item.tier for item in held)
        for tier in range(1, 6):
            out[f"{prefix}tier_{tier}"] = counts[tier]
        out[prefix + "item_souls"] = item_souls(held)

    out["at_sample"] = int(at_sample)
    out["net_worth_diff"] = _difference(
        teams["Team0"].net_worth, teams["Team1"].net_worth
    )
    for name in totals[0]:
        out[name + "_diff"] = _difference(totals[0][name], totals[1][name])
    return out
