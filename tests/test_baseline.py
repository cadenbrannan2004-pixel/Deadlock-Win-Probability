"""Draft-only baseline: training, round trip and the draft-feature guard."""

import json
import random

import duckdb
import numpy as np
import pytest

from soulledger.baseline import RATES, DraftModel, auc, fit, train

HEROES = [1, 2, 3, 4]


def _rows(n, seed=0):
    """Hero 1 on Team0 wins 80% of the time; Team1 hero 1 loses Team0 80%."""
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        side = rng.choice([1, -1])
        heroes = {f"hero_{h}": 0 for h in HEROES}
        heroes["hero_1"] = side
        heroes[f"hero_{rng.choice(HEROES[1:])}"] = -side
        won = rng.random() < (0.8 if side == 1 else 0.2)
        rate = None if i % 7 == 0 else rng.uniform(0.45, 0.55)
        split = "train" if i < n * 0.6 else "valid" if i < n * 0.8 else "test"
        for t in (0, 60):  # The t = 60 row must be ignored.
            rows.append(
                dict(
                    match_id=i,
                    t=t,
                    **heroes,
                    counter_rate=rate,
                    team0_synergy_rate=0.5,
                    team1_synergy_rate=0.5,
                    team0_net_worth=1000 * t,
                    team0_won=won,
                    split=split,
                )
            )
    return rows


@pytest.fixture
def dataset(tmp_path):
    path = tmp_path / "training.parquet"
    with duckdb.connect() as db:
        db.execute(
            "COPY (SELECT unnest(?, recursive:=true)) TO ? (FORMAT PARQUET)",
            [_rows(400), str(path)],
        )
    path.with_suffix(".json").write_text(json.dumps({"hero_ids": HEROES}))
    return path


def test_trains_saves_and_round_trips(dataset, tmp_path):
    output = tmp_path / "models" / "draft.json"
    report = train(dataset, output)
    assert report["matches"] == {"train": 240, "valid": 80, "test": 80}
    test = report["test"]
    assert test["draft_baseline"]["auc"] > 0.7
    assert test["draft_baseline"]["log_loss"] < test["base_rate"]["log_loss"]
    assert sum(b["n"] for b in test["draft_baseline"]["calibration"]) == 80
    assert json.loads(output.with_suffix(".metrics.json").read_text()) == report

    model = DraftModel.load(output)
    assert model.hero_ids == HEROES
    assert model.features == [f"hero_{h}" for h in HEROES] + list(RATES)
    vector = {f"hero_{h}": 0 for h in HEROES} | dict.fromkeys(RATES)
    vector |= {"hero_1": 1, "hero_2": -1, "team0_net_worth": 9999}
    p = model.predict(vector)
    assert p > 0.6
    assert model.predict(vector | {"hero_1": -1, "hero_2": 1}) < 0.4
    assert DraftModel.load(output).predict(vector) == p


def test_rejects_non_draft_features(tmp_path):
    x = np.zeros((4, 1))
    y = np.array([0.0, 1, 0, 1])
    with pytest.raises(ValueError, match="Non-draft"):
        fit(x, y, ["team0_net_worth"], HEROES, 1.0)
    model = fit(x, y, ["hero_1"], HEROES, 1.0)
    path = tmp_path / "model.json"
    model.save(path)
    saved = json.loads(path.read_text())
    path.write_text(json.dumps(saved | {"features": ["team0_kills"]}))
    with pytest.raises(ValueError, match="Non-draft"):
        DraftModel.load(path)


def test_auc_counts_ties_as_half():
    y = np.array([0, 0, 1, 1])
    assert auc(y, np.array([0.1, 0.4, 0.35, 0.8])) == 0.75
    assert auc(y, np.full(4, 0.5)) == 0.5
