"""Rank enemies for one hero using pre-match results and current resources."""

from collections import Counter
from dataclasses import dataclass
from statistics import median
from typing import Literal

from soulledger.features import Priors, item_souls
from soulledger.timeline import TEAMS, MatchState

MIN_MATCHES = 100
PRIOR_MATCHES = 2_000
SOUL_FLOOR = 5_000
# Roughly three median sampling errors in the validation priors.
MIN_MATCHUP_POINTS = 0.5
MIN_LIVE_POINTS = 1.0


@dataclass(frozen=True)
class Threat:
    """One enemy's ranking points, observed values and strongest positive signal."""

    hero_id: int
    slot: int
    score: float
    matchup_points: float
    economy_points: float
    item_points: float
    counters_you: bool
    matchup_rate: float | None
    expected_rate: float | None
    matches: int
    net_worth: int | None
    item_souls: int | None
    reason_kind: Literal["matchup", "economy", "items", "resources", "none"]
    reason: str


def _expected(priors: Priors, enemy: int, selected: int) -> float | None:
    enemy_rate = priors.other_win_rates.get((enemy, selected))
    selected_rate = priors.other_win_rates.get((selected, enemy))
    # In an asymmetric response, the absent reverse pair is already excluded.
    if (selected, enemy) not in priors.counters:
        selected_rate = priors.hero_win_rates.get(selected)
    if enemy_rate is None or selected_rate is None:
        return None
    return min(1.0, max(0.0, 0.5 + enemy_rate - selected_rate))


def _matchup(rate: float | None, expected: float | None, matches: int) -> float:
    if rate is None or expected is None or matches < MIN_MATCHES:
        return 0.0
    # One point per percentage point after shrinking toward the expected rate.
    return 100 * (rate - expected) * matches / (matches + PRIOR_MATCHES)


def _relative(values: list[int | None], weight: float) -> list[float]:
    """Compare all six to their median, or omit the signal for everyone."""
    known = [v for v in values if v is not None]
    if len(known) != len(values):
        return [0.0] * len(values)
    middle = median(known)
    scale = max(SOUL_FLOOR, middle)
    return [weight * max(-0.5, min(0.5, (v - middle) / scale)) for v in known]


def rank_threats(state: MatchState, hero_id: int, priors: Priors) -> list[Threat]:
    """Return the six enemies in descending threat order, breaking ties by hero and slot."""
    if priors.window_end >= state.start_time:
        raise ValueError("Prior window must close before match start")
    if state.time_s < 0 or any(
        p.stats is not None and p.stats.sampled_at > state.time_s for p in state.players
    ):
        raise ValueError("Invalid time or future stat sample")
    teams = Counter(p.team for p in state.players)
    slots = {p.slot for p in state.players}
    if teams != {team: 6 for team in TEAMS} or len(slots) != 12:
        raise ValueError("Expected two teams of six with distinct slots")
    own = [p for p in state.players if p.hero_id == hero_id]
    if len(own) != 1:
        raise ValueError("Expected exactly one player with the selected hero")
    enemies = [p for p in state.players if p.team != own[0].team]
    # Wins belong to the first hero. Never substitute the reverse pair.
    pairs = [(p.hero_id, hero_id) for p in enemies]
    rates = [priors.counters.get(pair) for pair in pairs]
    counts = [priors.counter_matches.get(pair, 0) for pair in pairs]
    expected = [_expected(priors, *pair) for pair in pairs]
    matchup = [
        _matchup(r, baseline, n)
        for r, baseline, n in zip(rates, expected, counts, strict=True)
    ]
    worth = [p.stats.net_worth if state.time_s and p.stats else None for p in enemies]
    items = [
        item_souls(priors.items[i] for i in p.items)
        if state.time_s and all(i in priors.items for i in p.items)
        else None
        for p in enemies
    ]
    economy = _relative(worth, 20)
    inventory = _relative(items, 10)

    weakest_matchup = min(matchup)
    ranked = []
    for i, enemy in enumerate(enemies):
        # A shared matchup advantage cannot distinguish these enemies.
        matchup_edge = matchup[i] if matchup[i] > weakest_matchup else 0.0
        live = max(economy[i], inventory[i])
        # Two modest leads can together explain a high rank.
        combined = (
            live < MIN_LIVE_POINTS and economy[i] + inventory[i] >= MIN_LIVE_POINTS
        )
        if combined:
            live = economy[i] + inventory[i]
        if matchup_edge >= MIN_MATCHUP_POINTS and (
            live < MIN_LIVE_POINTS or matchup_edge >= live
        ):
            kind = "matchup"
            reason = (
                f"Wins about {10 * matchup_edge:.0f} more games per 1,000 against "
                "your hero than usual for these two heroes."
            )
        elif combined:
            kind = "resources"
            reason = (
                f"Net worth ({worth[i]:,} souls) and items ({items[i]:,} souls) "
                "are both above the enemy team's median."
            )
        elif live >= MIN_LIVE_POINTS and live == economy[i]:
            kind = "economy"
            reason = f"Net worth is {worth[i]:,} souls, above the enemy team's median."
        elif live >= MIN_LIVE_POINTS:
            kind = "items"
            reason = (
                f"Holds {items[i]:,} souls in items, above the enemy team's median."
            )
        else:
            kind = "none"
            if rates[i] is None or expected[i] is None or counts[i] < MIN_MATCHES:
                reason = "Too little history to judge this matchup."
            elif state.time_s == 0:
                reason = "No clear counter advantage against your hero."
            else:
                reason = "No clear advantage stands out."
        ranked.append(
            Threat(
                hero_id=enemy.hero_id,
                slot=enemy.slot,
                score=matchup[i] + economy[i] + inventory[i],
                matchup_points=matchup[i],
                economy_points=economy[i],
                item_points=inventory[i],
                counters_you=matchup[i] >= MIN_MATCHUP_POINTS,
                matchup_rate=rates[i],
                expected_rate=expected[i],
                matches=counts[i],
                net_worth=worth[i],
                item_souls=items[i],
                reason_kind=kind,
                reason=reason,
            )
        )
    return sorted(ranked, key=lambda t: (-t.score, t.hero_id, t.slot))
