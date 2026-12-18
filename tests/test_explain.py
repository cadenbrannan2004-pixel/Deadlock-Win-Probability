"""Exercise the raw margin with a tiny booster and isolate wording with fixed contributions."""

from collections import Counter
from dataclasses import asdict
from itertools import chain
from math import fsum
from unittest.mock import Mock

import lightgbm as lgb
import numpy as np
import pytest

from soulledger.explain import Factor, _groups, top_factors
from soulledger.features import Priors, snapshot
from soulledger.timeline import Timeline
from soulledger.train_win_model import WinModel, feature_names

HEROES = list(range(1, 45))
NAMES = feature_names(HEROES)


@pytest.fixture
def draft(match_rows):
    priors = Priors(
        0, {(21, 27): 0.54}, {(21, 22): 0.51, (27, 28): 0.48}, {}, tuple(HEROES)
    )
    return snapshot(Timeline(match_rows, item_ids=[]).state_at(0), 0, priors)


def fixed_model(**amounts):
    # Nonzero base and reversed columns make sign and ordering mistakes visible.
    names = NAMES[::-1]
    booster = Mock()
    booster.feature_name.return_value = names
    booster.predict.return_value = np.array(
        [[*(amounts.get(n, 0) for n in names), 0.25]]
    )
    return WinModel(booster, HEROES, -0.7, 1.2)


def test_every_feature_belongs_to_exactly_one_group(draft):
    columns = list(chain.from_iterable(_groups(HEROES).values()))
    assert len(columns) == 109
    assert Counter(columns) == Counter(NAMES) == Counter(draft.keys())


def test_raw_additivity_and_order_with_real_booster(draft):
    rng = np.random.default_rng(42)
    x = np.zeros((128, len(NAMES)))
    cols = [
        NAMES.index(k)
        for k in ("time_s", "at_sample", "counter_rate", "team0_synergy_rate")
    ]
    x[:, cols] = rng.random((128, len(cols)))
    y = x.sum(axis=1) > 2.25
    booster = lgb.train(
        dict(objective="binary", num_threads=1, verbosity=-1, min_data_in_leaf=4),
        lgb.Dataset(x, label=y, feature_name=NAMES),
        num_boost_round=8,
    )
    model = WinModel(booster, HEROES, -0.7, 1.2)
    row = np.array([[draft[n] for n in NAMES]], dtype=float)
    raw = booster.predict(row, raw_score=True, num_threads=1)[0]
    assert model.predict(draft) == pytest.approx(1 / (1 + np.exp(0.7 - 1.2 * raw)))
    for team, sign in (("Team0", 1), ("Team1", -1)):
        for limit in (0, 1, 3, 50):
            e = top_factors(
                dict(reversed(draft.items())), team=team, model=model, limit=limit
            )
            assert set(asdict(e)) == {
                "team",
                "base_value",
                "factors",
                "other",
                "raw_score",
                "scale",
            }
            assert e.team == team and e.scale == "raw_log_odds"
            assert len(e.factors) == min(limit, 2)
            assert all(isinstance(f, Factor) for f in e.factors)
            assert e.raw_score == pytest.approx(sign * raw, abs=1e-12)
            assert fsum(
                [e.base_value, e.other, *(f.contribution for f in e.factors)]
            ) == pytest.approx(e.raw_score, abs=1e-12)


def test_group_before_ranking_and_flip_even_when_lead_counts_against_you(draft):
    model = fixed_model(
        team0_net_worth=1,
        team1_net_worth=-2,
        net_worth_diff=-3,
        team0_walkers=-1,
        team1_walkers=-2,
        team1_tier_3=1,
        time_s=10,
    )
    state = draft | dict(
        time_s=1500,
        team0_net_worth=56200,
        team1_net_worth=50000,
        net_worth_diff=6200,
        team1_walkers=2,
        team1_tier_3=1,
    )
    a, b = [
        top_factors(state, model=model, team=t, limit=2) for t in ("Team0", "Team1")
    ]
    assert a.factors == (
        Factor("net_worth", "Your team leads by 6,200 souls.", -4, "enemy team"),
        Factor(
            "walkers", "The enemy team has destroyed 2 more walkers.", -3, "enemy team"
        ),
    )
    assert b.factors == (
        Factor("net_worth", "The enemy team leads by 6,200 souls.", 4, "your team"),
        Factor("walkers", "Your team has destroyed 2 more walkers.", 3, "your team"),
    )
    assert a.base_value == -b.base_value == 0.25
    assert a.other == -b.other == 11
    assert a.raw_score == -b.raw_score == 4.25


def test_draft_only_shows_picks_and_historical_rates(draft):
    model = fixed_model(
        hero_21=4,
        hero_27=-1,
        hero_1=1,
        counter_rate=-2,
        team0_synergy_rate=2,
        team1_synergy_rate=-1,
        team0_kills=10,
        team0_cs=11,
        at_sample=12,
    )
    names = {21: "Abrams", 27: "Warden"}
    a, b = [
        top_factors(draft, model=model, team=t, hero_names=names, limit=50)
        for t in ("Team0", "Team1")
    ]
    assert [f.key for f in a.factors] == ["picks", "matchups", "synergy"]
    assert [f.contribution for f in a.factors] == [4, -2, 1]
    assert [f.contribution for f in b.factors] == [-4, 2, -1]
    assert a.factors[0].text == "Abrams (your team) stands out among the picks."
    assert b.factors[0].text == "Abrams (enemy team) stands out among the picks."
    assert "54.0%" in a.factors[1].text and "46.0%" in b.factors[1].text
    assert "51.0% win rate vs. 48.0%" in a.factors[2].text
    assert "48.0% win rate vs. 51.0%" in b.factors[2].text
    assert a.other == -b.other == 33


def test_before_first_sample_hide_missing_and_timing_but_keep_events(draft):
    state = draft | dict(
        time_s=120,
        team0_kills=2,
        kills_diff=2,
        team1_deaths=1,
        deaths_diff=-1,
        team0_kd=2,
        team1_kd=-1,
        kd_diff=3,
        team1_tier_1=1,
        counter_rate=None,
        team0_synergy_rate=np.nan,
    )
    model = fixed_model(
        kills_diff=1,
        team1_deaths=1,
        kd_diff=1,
        team1_tier_1=-1,
        team0_sample_age_s_2=4,
        team0_net_worth=5,
        level_diff=6,
        team1_walkers=7,
        team1_synergy_rate=8,
        counter_rate=9,
    )
    e = top_factors(state, model=model, limit=99)
    assert e.factors == (
        Factor(
            "combat", "Your team has 2 more kills and 1 fewer death.", 3, "your team"
        ),
        Factor("tier_1", "The enemy team has 1 more tier 1 item.", -1, "enemy team"),
    )
    assert e.other == 39
    flipped = top_factors(state, model=model, team="Team1")
    assert flipped.factors[0].text == "Your team has 2 fewer kills and 1 more death."


def test_input_validation_matches_prediction(draft):
    model = fixed_model()
    for invalid in (draft | {"future": 1}, {"time_s": 0}):
        with pytest.raises(ValueError, match="catalog"):
            model.predict(invalid)
        with pytest.raises(ValueError, match="catalog"):
            top_factors(invalid, model=model)
    with pytest.raises(ValueError):
        top_factors(draft, model=model, team="Team2")
    with pytest.raises(ValueError):
        top_factors(draft, model=model, limit=-1)
    model.booster.predict.assert_not_called()


def test_ties_and_fresh_samples_keep_timing_hidden(draft):
    model = fixed_model(
        team0_walkers=1, team1_deaths=2, team1_sample_age_s_3=12, at_sample=-5
    )
    state = draft | dict(
        time_s=600,
        team0_walkers=1,
        team1_walkers=1,
        team0_kills=2,
        team1_kills=2,
        team0_deaths=2,
        team1_deaths=2,
        team1_sample_age_s_3=0,
        at_sample=1,
    )
    result = top_factors(state, model=model)
    assert result.factors == ()
    assert result.other == 10
    assert result.base_value + result.other == result.raw_score


def test_picks_name_at_most_two_agreeing_heroes_and_never_an_absent_hero(draft):
    names = {21: "Abrams", 22: "Seven", 27: "Warden", 1: "Dynamo"}
    model = fixed_model(hero_21=-3, hero_22=-2, hero_27=-4, hero_1=-9, hero_28=1)
    a, b = [
        top_factors(draft, model=model, team=t, hero_names=names)
        for t in ("Team0", "Team1")
    ]
    assert a.factors == (
        Factor(
            "picks",
            "Warden (enemy team) and Abrams (your team) stand out among the picks.",
            -17,
            "enemy team",
        ),
    )
    assert b.factors == (
        Factor(
            "picks",
            "Warden (your team) and Abrams (enemy team) stand out among the picks.",
            17,
            "your team",
        ),
    )


@pytest.mark.parametrize(
    "amounts",
    [
        dict(hero_21=3, hero_22=2, hero_27=-4),  # Strongest pick opposes the net.
        dict(hero_21=2, hero_1=-3),  # Absent hero reverses the picked sum.
        dict(hero_21=1, hero_27=-1, hero_1=1),  # Picked heroes cancel.
    ],
)
def test_mixed_picks_keep_the_full_group_value(draft, amounts):
    model = fixed_model(**amounts)
    for team, sign in (("Team0", 1), ("Team1", -1)):
        result = top_factors(draft, team=team, model=model)
        (factor,) = result.factors
        assert factor.text == "The hero picks are mixed."
        assert factor.contribution == sign * sum(amounts.values())
        assert (
            result.base_value + factor.contribution + result.other == result.raw_score
        )


def test_opposing_pick_outweighs_only_second_candidate(draft):
    model = fixed_model(hero_21=4, hero_22=2, hero_27=-3)
    result = top_factors(draft, model=model)
    assert result.factors == (
        Factor(
            "picks", "Hero 21 (your team) stands out among the picks.", 3, "your team"
        ),
    )


def test_threshold_is_inclusive_and_applied_after_grouping(draft):
    model = fixed_model(
        hero_21=0.01,
        hero_27=0.01,
        counter_rate=-0.02,
        team0_synergy_rate=1,
        team1_synergy_rate=-0.981,
    )
    for team, sign in (("Team0", 1), ("Team1", -1)):
        e = top_factors(draft, team=team, model=model)
        assert [f.key for f in e.factors] == ["picks", "matchups"]
        assert e.other == pytest.approx(sign * 0.019)
        assert e.raw_score == pytest.approx(sign * 0.269)
        assert e.raw_score == pytest.approx(
            e.base_value + e.other + sum(f.contribution for f in e.factors)
        )


@pytest.mark.parametrize("offset", [0, 0.0001])
def test_tied_rates_and_items_do_not_displace_untied_factors(draft, offset):
    model = fixed_model(
        counter_rate=3,
        team1_synergy_rate=2,
        team0_item_souls=-1,
        team1_tier_1=0.5,
        team0_deaths=-0.25,
        hero_21=-0.019,
    )
    state = draft | dict(
        time_s=120,
        counter_rate=0.5 + offset,
        team1_synergy_rate=0.51 - offset,
        team0_item_souls=1600,
        team1_item_souls=1600,
        team1_tier_1=2,
        team0_deaths=1,
        deaths_diff=1,
        team0_kd=-1,
        kd_diff=-1,
    )
    result = top_factors(state, model=model)
    assert [f.key for f in result.factors] == ["tier_1", "combat"]
    assert result.factors[1].text == "Your team has 1 more death."
    assert result.other == pytest.approx(3.981)
    assert result.raw_score == pytest.approx(4.481)
