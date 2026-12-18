"""Detect new power spikes for one player from successive match states."""

from dataclasses import dataclass
from statistics import median
from typing import Literal

from soulledger.assets import AssetTable, Hero
from soulledger.features import Priors
from soulledger.threats import Threat, rank_threats
from soulledger.timeline import MatchState

ITEM_COOLDOWN_S = 240
LEAD_SOULS = 6_400
REARM_SOULS = 3_200


@dataclass(frozen=True)
class Spike:
    time_s: int
    hero_id: int
    slot: int
    kind: Literal["item", "souls"]
    text: str
    item_ids: tuple[int, ...] = ()
    soul_lead: int | None = None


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
        self._ahead: set[int] = set()
        self.reset()

    def reset(self) -> None:
        """Rebaseline on reconnect, keeping completed items and prior alerts."""
        self._baseline = True
        self._had_worth = False

    def update(self, state: MatchState) -> list[Spike]:
        """Return alerts in observation order, including both kinds if simultaneous."""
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
        top = ranks[0]
        hero = self.heroes.by_id.get(top.hero_id)
        name = hero.name if hero else f"Hero {top.hero_id}"
        alerts = []
        players = {p.slot: p for p in state.players}
        # Observe everyone, even off the top spot and during cooldown.
        new = []
        for enemy in ranks:
            for item_id in players[enemy.slot].items:
                item = self.priors.items.get(item_id)
                if item is None or item.tier != 4 or not item.shopable:
                    continue
                key = (enemy.slot, item_id)
                if key not in self._seen:
                    self._seen.add(key)
                    if enemy.slot == top.slot:
                        new.append(item)
        last = self._last_item.get(top.slot)
        if new and not self._baseline and (last is None or t - last >= ITEM_COOLDOWN_S):
            self._last_item[top.slot] = t
            labels = " and ".join(item.name for item in new)
            alerts.append(
                Spike(
                    t,
                    top.hero_id,
                    top.slot,
                    "item",
                    f"{name} finished {labels}.",
                    item_ids=tuple(item.id for item in new),
                )
            )
        self._baseline = False

        samples = [players[r.slot].stats for r in ranks]
        times = [s.sampled_at for s in samples if s is not None]
        if len(times) != len(ranks) or max(times) - min(times) > 3:
            self._had_worth = False
        else:
            lead = self._crossing(ranks)
            if lead is not None:
                alerts.append(
                    Spike(
                        t,
                        top.hero_id,
                        top.slot,
                        "souls",
                        f"{name} leads three teammates by at least {lead:,} souls.",
                        soul_lead=lead,
                    )
                )
        return alerts

    def _crossing(self, ranks: list[Threat]) -> int | None:
        """Record all crossings so a later rank change cannot replay one."""
        worth = {r.slot: r.net_worth for r in ranks if r.net_worth is not None}
        if len(worth) != len(ranks):
            self._had_worth = False
            return None
        middle = median(worth.values())
        crossed = None
        for slot, value in worth.items():
            lead = value - middle
            if lead <= REARM_SOULS:
                self._ahead.discard(slot)
            elif lead >= LEAD_SOULS and slot not in self._ahead:
                if self._had_worth and slot == ranks[0].slot:
                    crossed = int(lead)
                self._ahead.add(slot)
        self._had_worth = True
        return crossed
