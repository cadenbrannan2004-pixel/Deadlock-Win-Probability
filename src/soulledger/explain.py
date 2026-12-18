"""Grouped LightGBM contributions in the chosen team's uncalibrated log odds."""

from collections.abc import Mapping
from dataclasses import dataclass
from math import fsum, isfinite

from soulledger.timeline import TEAMS
from soulledger.train_win_model import WinModel


@dataclass(frozen=True)
class Factor:
    key: str
    text: str
    contribution: float
    favors: str


@dataclass(frozen=True)
class Explanation:
    team: str
    base_value: float
    factors: tuple[Factor, ...]
    other: float
    raw_score: float
    scale: str = "raw_log_odds"


_STATS = {
    "net_worth": ("soul", "souls"),
    "level": ("level", "levels"),
    "cs": ("last hit", "last hits"),
    "denies": ("deny", "denies"),
    "assists": ("assist", "assists"),
}
_STRUCTURES = {
    "guardians": "guardian",
    "walkers": "walker",
    "barracks": "barracks",
    "shrines": "shrine",
    "titans": "titan",
}
_PAIRS = {
    **{key: (noun, key) for key, noun in _STRUCTURES.items()},
    "mid_boss": ("Mid Boss kill", "Mid Boss kills"),
    "item_souls": ("soul in items", "souls in items"),
    **{f"tier_{n}": (f"tier {n} item", f"tier {n} items") for n in range(1, 6)},
}


def _groups(heroes: list[int]) -> dict[str, tuple[str, ...]]:
    def pair(key):
        return (f"team0_{key}", f"team1_{key}")

    def stat(key):
        return (*pair(key), f"{key}_diff")

    return {
        "picks": tuple(f"hero_{h}" for h in heroes),
        "matchups": ("counter_rate",),
        "synergy": pair("synergy_rate"),
        "combat": (*stat("kills"), *stat("deaths"), *stat("kd")),
        **{key: stat(key) for key in _STATS},
        **{key: pair(key) for key in _PAIRS},
        "timing": (
            "time_s",
            "at_sample",
            *(f"team{i}_sample_age_s_{j}" for i in (0, 1) for j in range(1, 7)),
        ),
    }


def _combat(values: list[float], side: int) -> str:
    # Each stat is Team0, Team1, difference. K-D adds no new observed value.
    kills, _, kill_diff, deaths, _, death_diff, *_ = values
    comparisons = []
    for diff, noun in ((kill_diff, "kill"), (death_diff, "death")):
        if side == 1:
            diff = -diff
        if diff:
            direction = "more" if diff > 0 else "fewer"
            plural = "" if abs(diff) == 1 else "s"
            comparisons.append(f"{abs(diff):,.0f} {direction} {noun}{plural}")
    if comparisons:
        return f"Your team has {' and '.join(comparisons)}."
    return (
        f"Each team has {kills:g} {'kill' if kills == 1 else 'kills'} "
        f"and {deaths:g} {'death' if deaths == 1 else 'deaths'}."
    )


def _describe(
    key: str,
    values: list[float],
    side: int,
    heroes: list[int],
    hero_names: Mapping[int, str],
) -> str | None:
    if key == "picks":

        def roster(sign):
            return ", ".join(
                hero_names.get(h, f"Hero {h}")
                for h, pick in zip(heroes, values, strict=True)
                if pick == sign
            )

        sign = 1 if side == 0 else -1
        yours, theirs = roster(sign), roster(-sign)
        if yours and theirs:
            return f"Your picks are {yours}. Enemy picks are {theirs}."
        return None
    if key == "matchups":
        rate = values[0] if side == 0 else 1 - values[0]
        return f"Your heroes average a {rate:.1%} win rate in these matchups."
    own, enemy = values[side], values[1 - side]
    if key == "synergy":
        return f"Your hero pairs average a {own:.1%} win rate vs. {enemy:.1%} for enemy pairs."
    if not any(values):
        return None
    if key == "combat":
        return _combat(values, side)

    diff = abs(own - enemy)
    singular, plural = _STATS[key] if key in _STATS else _PAIRS[key]
    noun = singular if (diff or own) == 1 else plural
    verb = "has destroyed" if key in _STRUCTURES else "has"
    suffix = " in total" if key == "level" else ""
    if own == enemy:
        return f"Each team {verb} {own:,.0f} {noun}{suffix}."
    leader = "Your team" if own > enemy else "The enemy team"
    if key == "net_worth":
        return f"{leader} leads by {diff:,.0f} {noun}."
    return f"{leader} {verb} {diff:,.0f} more {noun}{suffix}."


def top_factors(
    snapshot: Mapping[str, float | None],
    *,
    team: str = "Team0",
    limit: int = 3,
    model: WinModel | None = None,
    hero_names: Mapping[int, str] | None = None,
) -> Explanation:
    """Rank groups by absolute net contribution. Positive favors the chosen team.

    Base, contributions, other and score are raw log odds before Platt calibration.
    Pass a loaded model and hero ID-to-name map for repeated live calls.
    """
    if team not in TEAMS or limit < 0:
        raise ValueError("Expected Team0 or Team1 and a nonnegative limit")
    side = TEAMS.index(team)
    if model is None:
        model = WinModel.load()
    row = model.ordered_row(snapshot)
    parts = model.booster.predict(row, pred_contrib=True, num_threads=1)[0]
    if side == 1:
        parts = -parts
    # LightGBM appends the expected raw score after the feature contributions.
    contributions = dict(zip(model.booster.feature_name(), parts[:-1], strict=True))
    factors = []
    hidden = []
    for key, columns in _groups(model.hero_ids).items():
        amount = fsum(contributions[c] for c in columns)
        if not amount:
            continue
        values = [snapshot[c] for c in columns]
        draft = snapshot["time_s"] == 0 and key not in ("picks", "matchups", "synergy")
        text = None
        if (
            key != "timing"
            and not draft
            and all(v is not None and isfinite(v) for v in values)
        ):
            text = _describe(key, values, side, model.hero_ids, hero_names or {})
        if text:
            favors = "your team" if amount > 0 else "enemy team"
            factors.append(Factor(key, text, amount, favors))
        else:
            hidden.append(amount)
    factors.sort(key=lambda f: abs(f.contribution), reverse=True)
    hidden.extend(f.contribution for f in factors[limit:])
    return Explanation(
        team, float(parts[-1]), tuple(factors[:limit]), fsum(hidden), fsum(parts)
    )
