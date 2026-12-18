"""Use the same twelve-player replay as M1-5 for the M2 snapshot contract."""

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from soulledger import features
from soulledger.api import DeadlockAPIClient
from soulledger.assets import AssetTable, GameAssets, Hero, Item, Slot
from soulledger.features import Priors, build_priors, snapshot
from soulledger.timeline import Timeline


@pytest.fixture
def priors():
    return Priors(
        hero_ids=tuple(range(1, 45)),
        window_end=1797465599,
        counters={(21, 27): 0.5, (22, 29): 0.7, (27, 21): 0.1},
        synergy={(21, 22): 0.6, (21, 23): 0.8, (27, 32): 0.4},
        items={
            i: Item(i, "Test", Slot.WEAPON, cost, tier, None, True)
            for i, tier, cost in [(101, 1, 800), (102, 5, 9999), (103, 2, 1600)]
        },
    )


def test_snapshot_phases(match_rows, priors):
    timeline = Timeline(match_rows, item_ids=priors.items)
    draft, mid, late = [snapshot(timeline.state_at(t), t, priors) for t in (0, 70, 150)]
    assert list(draft) == list(mid) == list(late)
    assert len(draft) == 109
    assert not any("neutral_kills" in key for key in draft)
    assert draft["hero_21"] == 1 and draft["hero_32"] == -1 and draft["hero_1"] == 0
    assert draft["counter_rate"] == pytest.approx(0.6)
    assert draft["team0_synergy_rate"] == pytest.approx(0.7)
    assert draft["team1_synergy_rate"] == 0.4
    for col in [
        "team0_net_worth",
        "team1_net_worth",
        "net_worth_diff",
        "cs_diff",
        "team0_assists",
        "team1_sample_age_s_2",
        "level_diff",
    ]:
        assert draft[col] is None
    assert draft["at_sample"] == draft["team0_item_souls"] == draft["kd_diff"] == 0
    assert mid["time_s"] == 70 and mid["team0_sample_age_s_1"] == 30
    assert mid["team0_net_worth"] == 621 and mid["team1_net_worth"] == 657
    assert mid["at_sample"] == 0 and mid["net_worth_diff"] == -36
    assert mid["team0_cs"] == 12 and mid["team1_denies"] == 6
    assert mid["team0_guardians"] == 1 and mid["team1_guardians"] == 0
    assert mid["kills_diff"] == 1 and mid["deaths_diff"] == -1 and mid["kd_diff"] == 2
    assert mid["team0_tier_1"] == 1 and mid["team0_item_souls"] == 800
    assert late["at_sample"] == 1 and late["team1_sample_age_s_5"] == 0
    assert late["team1_assists"] == 12
    assert late["team0_tier_5"] == 1 and late["team0_item_souls"] == 800
    assert late["team0_kills"] == 2


def test_sample_differences_and_missing_data(match_rows, priors):
    for key in ("creep_kills", "denies", "neutral_kills", "assists", "level"):
        match_rows[7]["stats." + key][0] += 2
    match_rows[0]["stats.time_stamp_s"][0] = 45
    timeline = Timeline(match_rows, item_ids=priors.items)
    early = snapshot(timeline.state_at(40), 40, priors)
    assert early["team0_cs"] is None and early["cs_diff"] is None
    assert early["at_sample"] == 0
    mid = snapshot(timeline.state_at(45), 45, replace(priors, counters={}, synergy={}))
    assert mid["counter_rate"] is None and mid["team1_synergy_rate"] is None
    assert mid["team0_sample_age_s_1"] == 0 and mid["team0_sample_age_s_2"] == 5
    for key in ("cs", "denies", "assists", "level"):
        assert mid[key + "_diff"] == -2


def test_mid_boss_credit_switch(match_rows, priors, monkeypatch):
    timeline = Timeline(match_rows, item_ids=priors.items)
    assert snapshot(timeline.state_at(109), 109, priors)["team1_mid_boss"] == 0
    state = timeline.state_at(110)
    kill = snapshot(state, 110, priors)
    assert kill["team0_mid_boss"] == 1 and kill["team1_mid_boss"] == 0
    monkeypatch.setattr(features, "CREDIT_MID_BOSS_CLAIM_AT_KILL", True)
    claim = snapshot(state, 110, priors)
    assert claim["team0_mid_boss"] == 0 and claim["team1_mid_boss"] == 1


def test_claim_and_core_cannot_reveal_outcome(match_rows, priors):
    state = Timeline(match_rows, item_ids=priors.items).state_at(150)
    vector = snapshot(state, 150, priors)
    assert not any("core" in key for key in vector)
    for row in match_rows:
        row["objectives.destroyed_time_s"][0] = 0
        row["mid_boss.team_claimed"] = ["Team0"]
    changed = Timeline(match_rows, item_ids=priors.items).state_at(150)
    assert changed != state
    assert snapshot(changed, 150, priors) == vector


def test_future_events_and_samples_do_not_leak(match_rows, priors):
    changed = deepcopy(match_rows)
    for row in changed:
        row["stats.net_worth"][1:] = [50000, 60000]
        row["stats.assists"][1:] = [10, 20]
        row["objectives.team"][0] = "Team1"
        row["mid_boss.team_claimed"] = ["Team0"]
        row["winning_team"] = "Team0"
    changed[0]["items.sold_time_s"][1] = 0
    changed[0]["items.item_id"][2] = 103
    changed[6]["death_details.killer_player_slot"][1] = 9
    original, altered = [
        Timeline(rows, item_ids=priors.items) for rows in (match_rows, changed)
    ]
    assert snapshot(original.state_at(70), 70, priors) == snapshot(
        altered.state_at(70), 70, priors
    )
    assert snapshot(original.state_at(150), 150, priors) != snapshot(
        altered.state_at(150), 150, priors
    )


def test_reject_window_overlap_and_future_state(match_rows, priors):
    state = Timeline(match_rows, item_ids=priors.items).state_at(70)
    for end in (state.start_time, state.start_time + 1):
        with pytest.raises(ValueError, match="before match start"):
            snapshot(state, 70, replace(priors, window_end=end))
    with pytest.raises(ValueError, match="Snapshot time"):
        snapshot(state, 69, priors)
    future = replace(
        state.players[0], stats=replace(state.players[0].stats, sampled_at=71)
    )
    with pytest.raises(ValueError, match="Future stat"):
        snapshot(replace(state, players=(future, *state.players[1:])), 70, priors)


def test_prior_builder_uses_completed_days_and_cache(tmp_path, priors):
    assets = GameAssets(
        AssetTable([Hero(i, str(i), None, None, i != 5) for i in (20, 5, 1)]),
        AssetTable(priors.items.values()),
        AssetTable([]),
    )
    requests = []

    def replay(request):
        requests.append(request)
        endpoint = request.url.path.rsplit("/", 1)[1]
        data = Path(__file__).with_name("fixtures") / (endpoint + ".json")
        rows = json.loads(data.read_bytes())
        if endpoint == "hero-counter-stats":
            rows.append(
                {**rows[0], "enemy_hero_id": 1, "wins": 100, "matches_played": 200}
            )
        return httpx.Response(200, json=rows)

    with DeadlockAPIClient(
        cache_dir=tmp_path, transport=httpx.MockTransport(replay)
    ) as client:
        prior = build_priors(client, 1797531405, assets)
        assert build_priors(client, 1797465600, assets) == prior
        assert len(requests) == 2
        assert prior.hero_ids == (1, 20)
        assert prior.window_end == 1797465599
        assert prior.counter_matches[20, 66] == 89681
        assert prior.hero_win_rates[20] == pytest.approx((43479 + 100) / (89681 + 200))
        assert prior.hero_win_rates[25] == pytest.approx(55934 / 113484)
        assert prior.other_win_rates[20, 66] == 0.5
        assert prior.other_win_rates[20, 1] == pytest.approx(43479 / 89681)
        assert (25, 66) not in prior.other_win_rates
        assert 66 not in prior.hero_win_rates
        assert requests[0].url.params["same_lane_filter"] == "false"
        assert prior.counters[20, 66] == pytest.approx(43479 / 89681)
        assert prior.synergy[1, 2] == pytest.approx(100279 / 180492)
        for request in requests:
            assert request.url.params["min_unix_timestamp"] == "1796256000"
            assert request.url.params["max_unix_timestamp"] == "1797465599"
        older = build_priors(client, 1797465599, assets)
        assert older.window_end == prior.window_end - 86400
        assert len(requests) == 4

    with DeadlockAPIClient(
        cache_dir=tmp_path, transport=httpx.MockTransport(replay)
    ) as other:
        cached = build_priors(other, 1797531405, assets)
        assert cached.counters is prior.counters
        assert cached.counter_matches is prior.counter_matches
        assert cached.hero_win_rates is prior.hero_win_rates
        assert cached.synergy is prior.synergy
    with DeadlockAPIClient(
        cache_dir=tmp_path / "other", transport=httpx.MockTransport(replay)
    ) as isolated:
        build_priors(isolated, 1797531405, assets)
    assert len(requests) == 6


def test_structure_types_and_future_objective_guard(match_rows, priors):
    from soulledger.timeline import Objective

    state = Timeline(match_rows, item_ids=priors.items).state_at(70)
    events = (
        Objective(10, "Tier2Lane1"),
        Objective(20, "Tier2Lane4"),
        Objective(30, "BarrackBossLane3"),
        Objective(40, "TitanShieldGenerator2"),
        Objective(70, "Titan"),
    )
    team = replace(state.teams[0], destroyed=events)
    vector = snapshot(replace(state, teams=(team, state.teams[1])), 70, priors)
    assert vector["team0_walkers"] == 2
    assert vector["team0_barracks"] == vector["team0_shrines"] == 1
    assert vector["team0_titans"] == 1
    future = replace(team, destroyed=(*events, Objective(71, "Titan")))
    with pytest.raises(ValueError, match="Future objective"):
        snapshot(replace(state, teams=(future, state.teams[1])), 70, priors)


def test_hero_features_ignore_player_slots(match_rows, priors):
    before = Timeline(match_rows, item_ids=priors.items).state_at(0)
    match_rows[0]["player_slot"], match_rows[1]["player_slot"] = 2, 1
    after = Timeline(match_rows, item_ids=priors.items).state_at(0)
    vector = snapshot(before, 0, priors)
    assert snapshot(after, 0, priors) == vector
    assert [key for key in vector if key.startswith("hero_")] == [
        f"hero_{i}" for i in priors.hero_ids
    ]
    assert not any(key.startswith(("team0_hero_", "team1_hero_")) for key in vector)


def test_rejects_roster_outside_catalog(match_rows, priors):
    draft = Timeline(match_rows, item_ids=priors.items).state_at(0)
    with pytest.raises(ValueError, match="missing from catalog.*32"):
        snapshot(draft, 0, replace(priors, hero_ids=tuple(range(1, 32))))
