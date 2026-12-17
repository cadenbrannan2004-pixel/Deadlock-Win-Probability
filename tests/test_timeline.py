"""A six-a-side match with irregular samples and repeated match-wide arrays."""

from copy import deepcopy

import duckdb
import pytest

from soulledger.timeline import Objective, Stats, Timeline, load_match

ITEMS = {101, 102, 103}


@pytest.fixture
def rows():
    return [
        {
            "match_id": 7,
            "player_slot": slot,
            "team": "Team0" if slot <= 6 else "Team1",
            "hero_id": 20 + slot,
            "items.game_time_s": [0, 25, 90, 120] if slot == 1 else [],
            "items.item_id": [999, 101, 102, 101] if slot == 1 else [],
            "items.sold_time_s": [0, 80, 0, 0] if slot == 1 else [],
            "death_details.game_time_s": [50, 130] if slot == 7 else [],
            "death_details.killer_player_slot": [1, 2] if slot == 7 else [],
            "stats.time_stamp_s": [40, 100, 150],
            "stats.net_worth": [100 + slot, 500, 900],
            "stats.creep_kills": [2, 9, 15],
            "stats.denies": [1, 3, 4],
            "stats.neutral_kills": [0, 2, 6],
            "stats.level": [2, 4, 5],
            "stats.assists": [0, 1, 2],
            "stats.kills": [99, 99, 99],
            "stats.deaths": [99, 99, 99],
            "objectives.destroyed_time_s": [140, 60, 0],
            "objectives.team_objective": ["Core", "Tier1Lane3", "Tier2Lane1"],
            "objectives.team": ["Team0", "Team1", "Team1"],
            "mid_boss.destroyed_time_s": [110],
            "mid_boss.team_killed": ["Team0"],
            "mid_boss.team_claimed": ["Team1"],
            "winning_team": "Team1",
        }
        for slot in range(1, 13)
    ]


def test_draft_and_sample_boundaries(rows):
    timeline = Timeline(reversed(rows), item_ids=ITEMS)
    draft = timeline.state_at(0)
    assert [p.slot for p in draft.players] == list(range(1, 13))
    assert all(
        p.stats is None and not p.items and p.kills == p.deaths == 0
        for p in draft.players
    )
    assert all(team.net_worth is None and not team.destroyed for team in draft.teams)
    first = timeline.state_at(40)
    assert first.players[0].stats == Stats(40, 101, 2, 1, 0, 2, 0)
    assert [team.net_worth for team in first.teams] == [621, 657]
    assert timeline.state_at(99).players[0].stats == first.players[0].stats
    assert timeline.state_at(100).players[0].stats == Stats(100, 500, 9, 3, 2, 4, 1)


@pytest.mark.parametrize("killer", [0, 2], ids=["environment", "self-kill"])
def test_exact_kills_and_uncredited_deaths(rows, killer):
    rows[1]["death_details.game_time_s"] = [51]
    rows[1]["death_details.killer_player_slot"] = [killer]
    timeline = Timeline(rows, item_ids=ITEMS)
    before = timeline.state_at(49)
    assert before.players[0].kills == before.players[6].deaths == 0
    for t in (50, 51):
        state = timeline.state_at(t)
        assert state.players[0].kills == state.players[6].deaths == 1
        assert sum(p.kills for p in state.players) == 1
        assert state.players[1].deaths == int(t >= 51)


@pytest.mark.parametrize(
    ("t", "held"),
    [
        (24, ()),
        (25, (101,)),
        (79, (101,)),
        (80, ()),
        (81, ()),
        (90, (102,)),
        (120, (102, 101)),
    ],
)
def test_inventory_excludes_abilities_and_tracks_sales_and_rebuys(rows, t, held):
    assert Timeline(rows, item_ids=ITEMS).state_at(t).players[0].items == held


def test_same_second_purchase_and_sale_leaves_no_item(rows):
    rows[0]["items.sold_time_s"][1] = 25
    assert Timeline(rows, item_ids=ITEMS).state_at(25).players[0].items == ()


def test_unknown_structure_owner_rejected(rows):
    rows[0]["objectives.team"][0] = "Unexpected"
    with pytest.raises(KeyError, match="Unexpected"):
        Timeline(rows, item_ids=ITEMS)


def test_objectives_are_once_per_match_and_credited_to_attacker(rows):
    timeline = Timeline(rows, item_ids=ITEMS)
    assert not timeline.state_at(59).teams[0].destroyed
    for t in (60, 61, 109):
        assert timeline.state_at(t).teams[0].destroyed == (Objective(60, "Tier1Lane3"),)
    assert timeline.state_at(110).teams[0].destroyed[-1] == Objective(110, "MidBoss")
    assert not timeline.state_at(139).teams[1].destroyed


def test_duckdb_load_and_end_state(rows):
    with duckdb.connect() as db:
        db.execute(
            "CREATE TABLE match_player AS SELECT unnest(?,recursive:=true)", [rows]
        )
        db.execute(
            "INSERT INTO match_player SELECT * REPLACE (8 AS match_id) FROM match_player"
        )
        timeline = load_match(db, 7, item_ids=ITEMS)
    end = timeline.state_at(150)
    assert end.match_id == 7
    assert end.players[1].hero_id == 22
    assert end.players[1].kills == 1
    assert end.players[6].deaths == 2
    assert end.players[0].stats == Stats(150, 900, 15, 4, 6, 5, 2)
    assert end.teams[1].destroyed == (Objective(140, "Core"),)
    assert [team.net_worth for team in end.teams] == [5400, 5400]


def test_future_changes_cannot_change_snapshot(rows):
    original = Timeline(rows, item_ids=ITEMS)
    changed = deepcopy(rows)
    for row in changed:
        for name, values in row.items():
            if name.startswith("stats."):
                values[1:] = [170, 200]
        row["objectives.destroyed_time_s"][0] = 200
        row["objectives.team_objective"][0] = "Titan"
        row["objectives.team"][0] = "Team1"
        row["mid_boss.destroyed_time_s"] = [190]
        row["mid_boss.team_killed"] = ["Team1"]
        row["winning_team"] = "Team0"
    changed[0]["items.sold_time_s"][1] = 0
    changed[0]["items.item_id"][2:] = [103, 102]
    changed[0]["items.game_time_s"][2:] = [105, 125]
    changed[6]["death_details.game_time_s"][1] = 115
    changed[6]["death_details.killer_player_slot"][1] = 3
    altered = Timeline(changed, item_ids=ITEMS)
    assert altered.state_at(150) != original.state_at(150)
    assert altered.state_at(70) == original.state_at(70)


@pytest.mark.parametrize("operation", ["append", "delete"])
def test_future_event_count_cannot_change_snapshot(rows, operation):
    original = Timeline(rows, item_ids=ITEMS)
    times = rows[6]["death_details.game_time_s"]
    killers = rows[6]["death_details.killer_player_slot"]
    if operation == "append":
        times.append(145)
        killers.append(3)
    else:
        times.pop()
        killers.pop()
    altered = Timeline(rows, item_ids=ITEMS)
    assert altered.state_at(150) != original.state_at(150)
    assert altered.state_at(70) == original.state_at(70)


def test_incomplete_match_rejected(rows):
    with pytest.raises(ValueError, match="12 distinct slots"):
        Timeline(rows[:-1], item_ids=ITEMS)


def test_team_net_worth_waits_for_all_six_samples(rows):
    rows[0]["stats.time_stamp_s"][0] = 45
    timeline = Timeline(rows, item_ids=ITEMS)
    assert [team.net_worth for team in timeline.state_at(40).teams] == [None, 657]
    assert timeline.state_at(45).teams[0].net_worth == 621


def test_reject_misaligned_arrays(rows):
    rows[0]["items.sold_time_s"].pop()
    with pytest.raises(ValueError):
        Timeline(rows, item_ids=ITEMS)


def test_reject_negative_time(rows):
    with pytest.raises(ValueError, match="non-negative"):
        Timeline(rows, item_ids=ITEMS).state_at(-1)
