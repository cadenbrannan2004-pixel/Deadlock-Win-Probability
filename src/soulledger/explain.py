"""Grouped LightGBM contributions in the chosen team's uncalibrated log odds."""

from collections.abc import Mapping
from dataclasses import dataclass
from math import fsum, isfinite

from soulledger.timeline import TEAMS
from soulledger.train_win_model import WinModel

# A shift of 0.02 raw log odds is roughly half a percentage point near 50%.
MIN_CONTRIBUTION = 0.02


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


def _picks(
    picked: list[tuple[float, int, float]],
    amount: float,
    side: int,
    hero_names: Mapping[int, str],
) -> str:
    # Unpicked heroes still count toward amount and can reverse its sign.
    mixed = "The hero picks are mixed."
    if fsum(value for value, _, _ in picked) * amount <= 0:
        return mixed
    opposing = max(
        (abs(value) for value, _, _ in picked if value * amount < 0), default=0
    )
    names = []
    own_pick = 1 if side == 0 else -1
    for value, hero, pick in sorted(picked, key=lambda p: -abs(p[0])):
        if value * amount <= 0 or abs(value) < opposing:
            continue
        team = "your team" if pick == own_pick else "enemy team"
        names.append(f"{hero_names.get(hero, f'Hero {hero}')} ({team})")
        if len(names) == 2:
            break
    if not names:
        return mixed
    verb = "stands" if len(names) == 1 else "stand"
    return f"{' and '.join(names)} {verb} out among the picks."


def _combat(values: list[float], side: int) -> str | None:
    # Each stat is Team0, Team1, difference. K-D adds no new observed value.
    _, _, kill_diff, _, _, death_diff, *_ = values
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
    return None


def _describe(key: str, values: list[float], side: int) -> str | None:
    if key == "matchups":
        # Suppress ties at the precision the player sees.
        if f"{values[0]:.1%}" == "50.0%":
            return None
        rate = values[0] if side == 0 else 1 - values[0]
        return f"Your heroes average a {rate:.1%} win rate in these matchups."
    if key == "combat":
        return _combat(values, side)
    own, enemy = values[side], values[1 - side]
    if own == enemy:
        return None
    if key == "synergy":
        ours, theirs = f"{own:.1%}", f"{enemy:.1%}"
        if ours == theirs:
            return None
        return (
            f"Your hero pairs average a {ours} win rate vs. {theirs} for enemy pairs."
        )

    diff = abs(own - enemy)
    singular, plural = _STATS[key] if key in _STATS else _PAIRS[key]
    noun = singular if diff == 1 else plural
    verb = "has destroyed" if key in _STRUCTURES else "has"
    suffix = " in total" if key == "level" else ""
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

    The limit is a ceiling. All groups may fall into other.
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
        values = [snapshot[c] for c in columns]
        if (
            abs(amount) < MIN_CONTRIBUTION
            or key == "timing"
            or (snapshot["time_s"] == 0 and key not in ("picks", "matchups", "synergy"))
            or any(v is None or not isfinite(v) for v in values)
        ):
            hidden.append(amount)
            continue
        if key == "picks":
            picked = [
                (contributions[c], hero, pick)
                for c, hero, pick in zip(columns, model.hero_ids, values, strict=True)
                if pick in (-1, 1)
            ]
            text = _picks(picked, amount, side, hero_names or {})
        else:
            text = _describe(key, values, side)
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
