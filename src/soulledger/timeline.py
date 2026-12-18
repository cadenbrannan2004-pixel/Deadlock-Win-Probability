"""Reconstruct live-safe snapshots from one complete six-a-side match."""

from bisect import bisect_right
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from operator import attrgetter
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection


@dataclass(frozen=True)
class Stats:
    sampled_at: int
    net_worth: int
    creep_kills: int
    denies: int
    neutral_kills: int | None
    level: int
    assists: int


@dataclass(frozen=True)
class PlayerState:
    slot: int
    team: str
    hero_id: int
    items: tuple[int, ...]
    kills: int
    deaths: int
    stats: Stats | None


@dataclass(frozen=True, order=True)
class Objective:
    destroyed_at: int
    name: str
    claimed_by: str | None = None


@dataclass(frozen=True)
class TeamState:
    team: str
    net_worth: int | None
    destroyed: tuple[Objective, ...]


@dataclass(frozen=True)
class MatchState:
    match_id: int
    start_time: int
    time_s: int
    players: tuple[PlayerState, ...]
    teams: tuple[TeamState, ...]


Row = Mapping[str, Any]
TEAMS = ("Team0", "Team1")
ARRAYS = {
    "items": ("game_time_s", "item_id", "sold_time_s"),
    "death_details": ("game_time_s", "killer_player_slot"),
    "stats": (
        "time_stamp_s",
        "net_worth",
        "creep_kills",
        "denies",
        "neutral_kills",
        "level",
        "assists",
    ),
    "objectives": ("destroyed_time_s", "team_objective", "team"),
    "mid_boss": ("destroyed_time_s", "team_killed", "team_claimed"),
}


def _events(row: Row, group: str):
    return zip(*(row[f"{group}.{field}"] for field in ARRAYS[group]), strict=True)


def _objectives(row: Row) -> dict[str, list[Objective]]:
    # Match-wide arrays are repeated on every player. Structure team is its owner.
    destroyed: dict[str, list[Objective]] = {team: [] for team in TEAMS}
    for when, name, owner in _events(row, "objectives"):
        if when:  # Zero denotes a structure still standing.
            attacker = {"Team0": "Team1", "Team1": "Team0"}[owner]
            destroyed[attacker].append(Objective(when, name))
    for when, killer, claimant in _events(row, "mid_boss"):
        if when:
            destroyed[killer].append(Objective(when, "MidBoss", claimant))
    for events in destroyed.values():
        events.sort()
    return destroyed


class Timeline:
    def __init__(self, rows: Iterable[Row], *, item_ids: Collection[int]):
        """Pass assets.items.by_id.keys() to exclude ability ranks from inventory."""
        roster = sorted(rows, key=lambda row: row["player_slot"])
        if (
            len({r["match_id"] for r in roster}) != 1
            or len({r["player_slot"] for r in roster}) != 12
            or Counter(r["team"] for r in roster) != {"Team0": 6, "Team1": 6}
        ):
            raise ValueError("Expected one match with 12 distinct slots, six per team")

        self.match_id = roster[0]["match_id"]
        start = roster[0]["start_time"]
        if isinstance(start, datetime):
            if start.utcoffset() is None:
                raise ValueError("start_time must be timezone-aware")
            start = int(start.timestamp())
        self.start_time = start
        self._objectives = _objectives(roster[0])
        self._roster = [(r["player_slot"], r["team"], r["hero_id"]) for r in roster]
        self._samples: dict[int, list[Stats]] = {}
        self._items: dict[int, list[tuple[int, int, int]]] = {}
        self._deaths: list[tuple[int, int, int]] = []
        for row in roster:
            slot = row["player_slot"]
            self._samples[slot] = sorted(
                (Stats(*values) for values in _events(row, "stats")),
                key=attrgetter("sampled_at"),
            )
            self._items[slot] = sorted(
                (event for event in _events(row, "items") if event[1] in item_ids),
                key=lambda event: event[0],
            )
            for when, killer in _events(row, "death_details"):
                self._deaths.append((when, slot, killer))

    def state_at(self, t: int) -> MatchState:
        """Include events through second t. Never expose a future sale or sample."""
        if t < 0:
            raise ValueError("Game time must be non-negative")
        kills: Counter[int] = Counter()
        deaths: Counter[int] = Counter()
        for when, victim, killer in self._deaths:
            if when <= t:
                deaths[victim] += 1
                if killer and killer != victim:
                    kills[killer] += 1

        players = []
        for slot, team, hero in self._roster:
            samples = self._samples[slot]
            end = bisect_right(samples, t, key=attrgetter("sampled_at"))
            items = tuple(
                item
                for bought, item, sold in self._items[slot]
                if bought <= t and (not sold or sold > t)
            )
            players.append(
                PlayerState(
                    slot,
                    team,
                    hero,
                    items,
                    kills[slot],
                    deaths[slot],
                    samples[end - 1] if end else None,
                )
            )

        teams = []
        for team in TEAMS:
            worth = [
                p.stats.net_worth
                for p in players
                if p.team == team and p.stats is not None
            ]
            events = tuple(
                event for event in self._objectives[team] if event.destroyed_at <= t
            )
            teams.append(
                TeamState(team, sum(worth) if len(worth) == 6 else None, events)
            )
        return MatchState(
            self.match_id, self.start_time, t, tuple(players), tuple(teams)
        )


COLUMNS = ["match_id", "start_time", "player_slot", "team", "hero_id"]
COLUMNS.extend(
    f"{group}.{field}" for group, fields in ARRAYS.items() for field in fields
)
# Fetch start_time as Unix seconds: DuckDB 2 needs pytz to return TIMESTAMPTZ to Python.
PROJECTION = ", ".join(
    "floor(epoch(start_time))::BIGINT AS start_time"
    if column == "start_time"
    else f'"{column}"'
    for column in COLUMNS
)


def load_match(
    db: "DuckDBPyConnection", match_id: int, *, item_ids: Collection[int]
) -> Timeline:
    """Load only roster and timeline columns from the M1-4 database."""
    rows = db.execute(
        f"SELECT {PROJECTION} FROM match_player WHERE match_id = ?", [match_id]
    ).fetchall()
    return Timeline(
        (dict(zip(COLUMNS, row, strict=True)) for row in rows), item_ids=item_ids
    )
