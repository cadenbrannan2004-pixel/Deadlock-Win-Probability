"""Detect new power spikes for one player from successive match states."""

from dataclasses import dataclass
from statistics import median
from typing import Literal

from soulledger.assets import AssetTable, Hero, Item
from soulledger.features import Priors
from soulledger.threats import Threat, rank_threats
from soulledger.timeline import MatchState

ITEM_COOLDOWN_S = 240
MIN_LEAD_SOULS = 3_200
LEAD_FRACTION = 0.25


@dataclass(frozen=True)
class Spike:
    time_s: int
    hero_id: int
    slot: int
    kind: Literal["item", "souls"]
    text: str
    is_top_threat: bool
    counters_you: bool
    item_ids: tuple[int, ...] = ()
    soul_lead: float | None = None


def _item_names(items: list[Item]) -> str:
    names = [item.name for item in items]
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


class SpikeDetector:
    """Follow one hero in one match. Use max_gap_s=None for continuous sparse replays."""

    def __init__(
        self,
        hero_id: int,
        priors: Priors,
        heroes: AssetTable[Hero],
        *,
        max_gap_s: int | None = 15,
    ):
        self.hero_id = hero_id
        self.priors = priors
        self.heroes = heroes
        self.max_gap_s = max_gap_s
        self._match_id: int | None = None
        self._last_time: int | None = None
        self._seen: set[tuple[int, int]] = set()
        self._last_item: dict[int, int] = {}
        self._rearm_at: dict[int, float] = {}
        self.reset()

    def reset(self) -> None:
        """Silence the next state without rewinding time. Short reconnects need no reset."""
        self._baseline = True
        self._had_worth = False

    def update(self, state: MatchState) -> list[Spike]:
        """Return alerts in threat rank order, item before souls for each enemy."""
        t = state.time_s
        if self._match_id is not None and state.match_id != self._match_id:
            raise ValueError("Use a new detector for each match")
        if self._last_time is not None and t < self._last_time:
            raise ValueError("Match states must be chronological")
        ranks = rank_threats(state, self.hero_id, self.priors)
        if (
            self._last_time is not None
            and self.max_gap_s is not None
            and t - self._last_time > self.max_gap_s
        ):
            self.reset()
        self._match_id = state.match_id
        self._last_time = t
        players = {p.slot: p for p in state.players}
        samples = [players[r.slot].stats for r in ranks]
        times = [s.sampled_at for s in samples if s is not None]
        crossings = self._crossings(ranks, times)
        alerts = []
        for rank, enemy in enumerate(ranks, start=1):
            slot = enemy.slot
            is_top = rank == 1
            # Observe everyone, even outside the alert ranks and during cooldown.
            new = self._completions(slot, players[slot].items)
            if self._baseline or not (is_top or enemy.counters_you):
                continue
            hero = self.heroes.by_id.get(enemy.hero_id)
            name = hero.name if hero else f"Hero {enemy.hero_id}"
            last = self._last_item.get(slot)
            if new and (last is None or t - last >= ITEM_COOLDOWN_S):
                self._last_item[slot] = t
                alerts.append(
                    Spike(
                        t,
                        enemy.hero_id,
                        slot,
                        "item",
                        f"{name} finished {_item_names(new)}.",
                        is_top_threat=is_top,
                        counters_you=enemy.counters_you,
                        item_ids=tuple(item.id for item in new),
                    )
                )
            if slot in crossings:
                lead = crossings[slot]
                alerts.append(
                    Spike(
                        t,
                        enemy.hero_id,
                        slot,
                        "souls",
                        f"{name} is about {round(lead, -2):,.0f} souls ahead "
                        "of a typical player on the enemy team.",
                        is_top_threat=is_top,
                        counters_you=enemy.counters_you,
                        soul_lead=lead,
                    )
                )
        self._baseline = False
        return alerts

    def _completions(self, slot: int, items: tuple[int, ...]) -> list[Item]:
        new = []
        for item_id in items:
            item = self.priors.items.get(item_id)
            if item is None or item.tier != 4 or not item.shopable:
                continue
            key = (slot, item_id)
            if key not in self._seen:
                self._seen.add(key)
                new.append(item)
        return new

    def _crossings(self, ranks: list[Threat], times: list[int]) -> dict[int, float]:
        """Record all crossings so a later rank change cannot replay one."""
        worth = {r.slot: r.net_worth for r in ranks if r.net_worth is not None}
        if (
            len(worth) != len(ranks)
            or len(times) != len(ranks)
            or max(times) - min(times) > 3
        ):
            self._had_worth = False
            return {}
        middle = median(worth.values())
        threshold = max(MIN_LEAD_SOULS, LEAD_FRACTION * middle)
        crossed = {}
        for slot, value in worth.items():
            lead = value - middle
            if slot in self._rearm_at:
                # A rising threshold alone must never re-arm a steady lead.
                if lead <= min(self._rearm_at[slot], threshold / 2):
                    del self._rearm_at[slot]
            elif lead >= threshold:
                if self._had_worth:
                    crossed[slot] = lead
                self._rearm_at[slot] = threshold / 2
        self._had_worth = True
        return crossed
