"""Fixed rosters test what the ranker can know at each instant."""

from dataclasses import replace

import pytest

from soulledger.assets import Item, Slot
from soulledger.features import Priors
from soulledger.threats import rank_threats
from soulledger.timeline import Timeline


@pytest.fixture
def priors():
    rates = {
        (27, 21): 0.4,
        (28, 21): 0.6,
        (29, 21): 1.0,
        (30, 21): 0.55,
        (21, 27): 0.6,
        (21, 31): 0.1,  # No reverse result for 31 against 21.
    }
    return Priors(
        window_end=0,
        hero_ids=tuple(range(21, 33)),
        counters=rates,
        counter_matches={pair: 20 if pair == (29, 21) else 2000 for pair in rates},
        synergy={},
        items={
            i: Item(i, str(i), Slot.WEAPON, cost, tier, None, True)
            for i, cost, tier in [(101, 800, 1), (102, 9999, 5), (103, 6400, 4)]
        },
    )


def test_draft_uses_enemy_wins_with_shrinkage_and_no_live_data(match_rows, priors):
    match_rows[0]["items.item_id"][0] = 103  # Even a 0:00 purchase is hidden at draft.
    state = Timeline(match_rows, item_ids=priors.items).state_at(0)
    ranked = rank_threats(state, 21, priors)
    assert [r.hero_id for r in ranked] == [28, 30, 29, 31, 32, 27]
    assert [r.score for r in ranked] == pytest.approx([5, 2.5, 0, 0, 0, -5])
    assert ranked[0].matchup_rate == 0.6 and ranked[0].matches == 2000
    assert ranked[0].reason == "Won 60.0% of 2,000 matches against your hero."
    assert ranked[2].matches == 20 and ranked[2].matchup_rate == 1
    assert ranked[3].matches == 0 and ranked[3].matchup_rate is None
    assert (
        ranked[2].reason
        == ranked[3].reason
        == "Too little matchup history and no clear live advantage."
    )
    assert ranked[-1].reason == "No clear advantage stands out."
    assert all(r.net_worth is None and r.item_souls is None for r in ranked)
    assert (
        rank_threats(replace(state, players=state.players[::-1]), 21, priors) == ranked
    )
    opposite = rank_threats(state, 27, priors)
    assert [r.hero_id for r in opposite] == [21, 22, 23, 24, 25, 26]
    assert opposite[0].score == pytest.approx(5)
    assert opposite[0].item_souls is None


def test_live_order_and_largest_positive_reason(match_rows, priors):
    for row in match_rows:
        row["stats.net_worth"][0] = 10000
    match_rows[6]["stats.net_worth"][0] = 15000
    match_rows[7]["stats.net_worth"][0] = 8000
    match_rows[8]["stats.net_worth"][0] = 11000
    state = Timeline(match_rows, item_ids=priors.items).state_at(70)
    players = tuple(
        replace(p, items=(103,)) if p.hero_id == 29 else p for p in state.players
    )
    ranks = rank_threats(replace(state, players=players), 21, priors)
    assert [r.hero_id for r in ranks] == [29, 27, 30, 28, 31, 32]
    assert [r.score for r in ranks] == pytest.approx([7, 5, 2.5, 1, 0, 0])
    assert ranks[0].reason_kind == "items" and ranks[0].item_points == 5
    assert (
        ranks[0].reason == "Holds 6,400 souls in items, above the enemy team's median."
    )
    assert ranks[1].reason_kind == "economy" and ranks[1].economy_points == 10
    assert (
        ranks[1].reason == "Net worth is 15,000 souls, above the enemy team's median."
    )
    assert ranks[3].reason_kind == "matchup" and ranks[3].economy_points == -4
    assert all(
        r.score == r.matchup_points + r.economy_points + r.item_points for r in ranks
    )


def test_items_before_samples_then_sale_and_placeholder(match_rows, priors):
    timeline = Timeline(match_rows, item_ids=priors.items)
    empty = replace(priors, counters={}, counter_matches={})

    def buyer(t):
        ranks = rank_threats(timeline.state_at(t), 27, empty)
        return next(r for r in ranks if r.hero_id == 21)

    assert buyer(24).score == 0
    assert buyer(25).item_points == pytest.approx(1.6)
    assert buyer(25).net_worth is None and buyer(25).reason_kind == "items"
    assert buyer(80).item_souls == 0
    assert buyer(90).item_souls == 0  # Tier 5 placeholder, no 9,999-soul boost.


def test_no_fabricated_edge_for_ties_or_incomplete_data(match_rows, priors):
    state = Timeline(match_rows, item_ids=priors.items).state_at(70)
    rates = {(h, 21): 0.6 for h in range(27, 33)}
    same = replace(priors, counters=rates, counter_matches=dict.fromkeys(rates, 2000))
    players = list(state.players)
    players[6] = replace(players[6], stats=None, items=(777,))
    players[7] = replace(
        players[7], stats=replace(players[7].stats, net_worth=99999), items=(103,)
    )
    ranks = rank_threats(replace(state, players=tuple(players)), 21, same)
    assert all(
        r.reason_kind == "none" and r.reason == "No clear advantage stands out."
        for r in ranks
    )
    assert all(r.economy_points == r.item_points == 0 for r in ranks)
    assert ranks[0].item_souls is None and ranks[0].net_worth is None


def test_unknown_item_keeps_economy_and_tiny_edges_get_no_reason(match_rows, priors):
    for row in match_rows:
        row["stats.net_worth"][0] = 10000
    match_rows[6]["stats.net_worth"][0] = 12000
    match_rows[7]["stats.net_worth"][0] = 10001
    state = Timeline(match_rows, item_ids=priors.items).state_at(70)
    players = list(state.players)
    players[6] = replace(players[6], items=(777,))
    players[7] = replace(players[7], items=(103,))
    even = replace(priors, counters=dict.fromkeys(priors.counters, 0.5))
    ranks = rank_threats(replace(state, players=tuple(players)), 21, even)
    assert all(r.item_points == 0 for r in ranks)
    assert ranks[0].score == 4 and ranks[0].reason_kind == "economy"
    assert 0 < ranks[1].score < 1 and ranks[1].reason_kind == "none"


def test_future_samples_items_and_neutrals_cannot_change_rank(match_rows, priors):
    original = Timeline(match_rows, item_ids=priors.items).state_at(70)
    match_rows[0]["items.sold_time_s"][1] = 100
    match_rows[1]["stats.net_worth"][1] = 50000
    match_rows[2]["stats.neutral_kills"][0] = 10000
    changed = Timeline(match_rows, item_ids=priors.items).state_at(70)
    assert rank_threats(original, 27, priors) == rank_threats(changed, 27, priors)


def test_invalid_roster_and_cutoffs(match_rows, priors):
    state = Timeline(match_rows, item_ids=priors.items).state_at(70)
    with pytest.raises(ValueError, match="exactly one"):
        rank_threats(state, 99, priors)
    duplicate = replace(state.players[0], hero_id=27)
    with pytest.raises(ValueError, match="exactly one"):
        rank_threats(
            replace(state, players=(duplicate, *state.players[1:])), 27, priors
        )
    with pytest.raises(ValueError, match="two teams"):
        rank_threats(replace(state, players=state.players[:-1]), 21, priors)
    with pytest.raises(ValueError, match="distinct slots"):
        repeated = replace(state.players[0], slot=state.players[1].slot)
        rank_threats(replace(state, players=(repeated, *state.players[1:])), 21, priors)
    with pytest.raises(ValueError, match="before match start"):
        rank_threats(state, 21, replace(priors, window_end=state.start_time))
    with pytest.raises(ValueError, match="future stat"):
        rank_threats(replace(state, time_s=39), 21, priors)
