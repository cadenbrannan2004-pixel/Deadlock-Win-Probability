"""Rank enemies for one hero using pre-match results and current resources."""

from collections import Counter
from dataclasses import dataclass
from statistics import median
from typing import Literal

from soulledger.features import Priors, item_souls
from soulledger.timeline import TEAMS, MatchState

# Hand-chosen scoring scales, not fitted probabilities.
MIN_MATCHES = 100
PRIOR_MATCHES = 2_000
SOUL_FLOOR = 5_000
MIN_REASON_POINTS = 1.0


@dataclass(frozen=True)
class Threat:
    """One enemy's ranking points, observed values and strongest positive signal."""

    hero_id: int
    slot: int
    score: float
    matchup_points: float
    economy_points: float
    item_points: float
    matchup_rate: float | None
    matches: int
    net_worth: int | None
    item_souls: int | None
    reason_kind: Literal["matchup", "economy", "items", "none"]
    reason: str


def _matchup(rate: float | None, matches: int) -> float:
    if rate is None or matches < MIN_MATCHES:
        return 0.0
    # Percentage points above even after adding an equal number of wins and losses.
    return 100 * (rate - 0.5) * matches / (matches + PRIOR_MATCHES)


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
    matchup = [_matchup(r, n) for r, n in zip(rates, counts, strict=True)]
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
        best = max(matchup_edge, economy[i], inventory[i])
        if best < MIN_REASON_POINTS:
            kind = "none"
            if rates[i] is None or counts[i] < MIN_MATCHES:
                reason = "Too little matchup history and no clear live advantage."
            else:
                reason = "No clear advantage stands out."
        elif best == matchup_edge:
            kind = "matchup"
            reason = f"Won {rates[i]:.1%} of {counts[i]:,} matches against your hero."
        elif best == economy[i]:
            kind = "economy"
            reason = f"Net worth is {worth[i]:,} souls, above the enemy team's median."
        else:
            kind = "items"
            reason = (
                f"Holds {items[i]:,} souls in items, above the enemy team's median."
            )
        ranked.append(
            Threat(
                hero_id=enemy.hero_id,
                slot=enemy.slot,
                score=matchup[i] + economy[i] + inventory[i],
                matchup_points=matchup[i],
                economy_points=economy[i],
                item_points=inventory[i],
                matchup_rate=rates[i],
                matches=counts[i],
                net_worth=worth[i],
                item_souls=items[i],
                reason_kind=kind,
                reason=reason,
            )
        )
    return sorted(ranked, key=lambda t: (-t.score, t.hero_id, t.slot))
