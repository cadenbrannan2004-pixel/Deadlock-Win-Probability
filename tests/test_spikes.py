"""Power spikes are transitions observed while the enemy ranks first."""

from dataclasses import replace

import pytest

from soulledger.assets import AssetTable, Hero, Item, Slot
from soulledger.features import Priors
from soulledger.spikes import Spike, SpikeDetector
from soulledger.timeline import Timeline


@pytest.fixture
def priors():
    items = {
        i: Item(i, name, Slot.WEAPON, cost, tier, None, shop)
        for i, name, cost, tier, shop in [
            (101, "Component", 3200, 3, True),
            (102, "Placeholder", 9999, 5, True),
            (103, "Leech", 6400, 4, True),
            (104, "Silencer", 6400, 4, True),
            (105, "Ricochet", 6400, 4, True),
            (106, "Non-shop", 6400, 4, False),
        ]
    }
    return Priors(0, {}, {}, items, tuple(range(21, 33)))


def detector(priors, hero=21, gap=15):
    heroes = AssetTable([Hero(i, "Haze", None, None, True) for i in (21, 27)])
    return SpikeDetector(hero, priors, heroes, max_gap_s=gap)


def test_sparse_timeline_upgrade_several_items_and_sale(match_rows, priors):
    # Watch from Team1. At 90 the upgrade consumes the component.
    buyer = match_rows[0]
    buyer["items.game_time_s"] = [25, 40, 60, 90, 90, 400]
    buyer["items.item_id"] = [101, 102, 106, 103, 104, 103]
    buyer["items.sold_time_s"] = [90, 0, 0, 120, 0, 0]
    replay = Timeline(match_rows, item_ids=priors.items)
    watch = detector(priors, hero=27, gap=None)
    for t in [0, 24, 25, 40, 60, 89]:
        assert watch.update(replay.state_at(t)) == []
    assert watch.update(replay.state_at(90)) == [
        Spike(
            90, 21, 1, "item", "Haze finished Leech and Silencer.", item_ids=(103, 104)
        )
    ]
    for t in [90, 91, 120, 400]:
        assert watch.update(replay.state_at(t)) == []


def test_cooldown_and_no_delayed_alert_for_suppressed_purchase(match_rows, priors):
    enemy = match_rows[6]
    enemy["items.game_time_s"] = [5, 244, 246]
    enemy["items.item_id"] = [103, 104, 105]
    enemy["items.sold_time_s"] = [0, 0, 0]
    replay = Timeline(match_rows, item_ids=priors.items)
    watch = detector(priors, gap=None)
    alerts = [
        alert
        for t in [0, 5, 244, 245, 246, 600]
        for alert in watch.update(replay.state_at(t))
    ]
    assert [(a.time_s, a.item_ids) for a in alerts] == [(5, (103,)), (246, (105,))]


@pytest.fixture
def state(match_rows, priors):
    base = Timeline(match_rows, item_ids=priors.items).state_at(70)

    def at(t, lead=0, items=(), rival=0):
        players = []
        for player in base.players:
            worth = 20000 + {7: lead, 8: rival}.get(player.slot, 0)
            stats = replace(player.stats, sampled_at=t, net_worth=worth)
            held = {7: items, 8: (104,) if rival else ()}
            players.append(
                replace(player, stats=stats, items=held.get(player.slot, ()))
            )
        return replace(base, time_s=t, players=tuple(players))

    return at


def test_lead_crossing_with_hysteresis_and_simultaneous_item(state, priors):
    watch = detector(priors)
    assert watch.update(state(180, 6399)) == []
    assert watch.update(state(183, 6400, (103,))) == [
        Spike(183, 27, 7, "item", "Haze finished Leech.", item_ids=(103,)),
        Spike(
            183,
            27,
            7,
            "souls",
            "Haze leads three teammates by at least 6,400 souls.",
            soul_lead=6400,
        ),
    ]
    for t, lead in [(186, 6399), (189, 6800), (192, 3201), (195, 7000), (198, 3200)]:
        assert watch.update(state(t, lead)) == []
    assert watch.update(state(201, 7200))[0].soul_lead == 7200


def test_rank_changes_do_not_replay_either_kind(state, priors):
    watch = detector(priors)
    # Rival stays first while Haze crosses and buys. No deferred alert when the rival falls behind.
    assert watch.update(state(180, rival=10000)) == []
    assert watch.update(state(183, 6500, (103,), rival=10000)) == []
    for t, rival in [(186, 4000), (189, 10000), (192, 4000)]:
        assert watch.update(state(t, 6500, (103,), rival=rival)) == []


@pytest.mark.parametrize("mode", ["late join", "disconnect", "gap"])
def test_no_backfill_on_join_or_resume(state, priors, mode):
    watch = detector(priors)
    if mode != "late join":
        assert watch.update(state(180)) == []
    if mode == "disconnect":
        watch.reset()
    t = 200 if mode == "gap" else 183
    assert watch.update(state(t, 7000, (103,))) == []
    assert watch.update(state(t + 3, 7000, (103,))) == []
    assert watch.update(state(t + 6, 7000, (103, 104)))[0].item_ids == (104,)


@pytest.mark.parametrize("missing", [True, False])
def test_partial_or_stale_samples_rebaseline_only_souls(state, priors, missing):
    watch = detector(priors)
    assert watch.update(state(180)) == []
    partial = state(186, 7000, (103,))
    players = list(partial.players)
    stats = None if missing else replace(players[8].stats, sampled_at=180)
    players[8] = replace(players[8], stats=stats)
    assert [s.kind for s in watch.update(replace(partial, players=tuple(players)))] == [
        "item"
    ]
    assert watch.update(state(189, 7000, (103,))) == []


def test_reject_wrong_match_and_backward_time_without_losing_history(state, priors):
    watch = detector(priors)
    assert watch.update(state(180)) == []
    with pytest.raises(ValueError, match="chronological"):
        watch.update(state(179, 7000))
    with pytest.raises(ValueError, match="new detector"):
        watch.update(replace(state(183, 7000), match_id=999))
    assert watch.update(state(183, 7000))[0].soul_lead == 7000


def test_replay_lead_uses_only_samples_available_so_far(match_rows, priors):
    for row in match_rows:
        row["stats.net_worth"] = [10000, 12000, 14000]
    match_rows[6]["stats.net_worth"] = [11000, 18400, 22000]
    replay = Timeline(match_rows, item_ids=priors.items)
    watch = detector(priors, gap=None)
    alerts = [
        alert
        for t in [0, 39, 40, 99, 100, 101, 149, 150]
        for alert in watch.update(replay.state_at(t))
    ]
    assert [(a.time_s, a.slot, a.soul_lead) for a in alerts] == [(100, 7, 6400)]


def test_new_major_item_while_worth_is_unknown(match_rows, priors):
    enemy = match_rows[6]
    enemy["items.game_time_s"] = [12]
    enemy["items.item_id"] = [103]
    enemy["items.sold_time_s"] = [0]
    replay = Timeline(match_rows, item_ids=priors.items)
    watch = detector(priors)
    assert watch.update(replay.state_at(0)) == []
    assert watch.update(replay.state_at(12))[0].text == "Haze finished Leech."
    assert watch.update(replay.state_at(15)) == []
