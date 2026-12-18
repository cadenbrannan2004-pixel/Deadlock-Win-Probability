"""Draft-only baseline: training, round trip and the draft-feature guard."""

import json
import random

import duckdb
import numpy as np
import pytest

from soulledger.baseline import RATES, DraftModel, auc, fit, metrics, train

HEROES = [1, 2, 3, 4]


def _rows(n, seed=0, by_rate=False):
    """Hero 1 on Team0 wins 80% of the time; Team1 hero 1 loses Team0 80%.

    With by_rate, counter_rate decides the winner, and hero 1 is a spurious signal that
    flips sign after the train split, so only the prior-only model generalizes.
    """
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
        if by_rate:
            rate = rng.uniform(0.45, 0.55)
            won = rng.random() < (0.85 if rate > 0.5 else 0.15)
            heroes["hero_1"] = (1 if won else -1) * (1 if split == "train" else -1)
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


def _write(path, rows):
    with duckdb.connect() as db:
        db.execute(
            "COPY (SELECT unnest(?, recursive:=true)) TO ? (FORMAT PARQUET)",
            [rows, str(path)],
        )
    path.with_suffix(".json").write_text(json.dumps({"hero_ids": HEROES}))
    return path


@pytest.fixture
def dataset(tmp_path):
    return _write(tmp_path / "training.parquet", _rows(400))


def test_trains_saves_and_round_trips(dataset, tmp_path):
    output = tmp_path / "models" / "draft.json"
    report = train(dataset, output)
    assert report["matches"] == {"train": 240, "valid": 80, "test": 80}
    assert report["selected"] == "draft_baseline"
    assert set(report["l2"]) == {"draft_baseline", "prior_only"}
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


def test_selects_prior_only_when_better_on_valid(tmp_path):
    path = _write(tmp_path / "training.parquet", _rows(400, by_rate=True))
    output = tmp_path / "draft.json"
    report = train(path, output)
    assert report["selected"] == "prior_only"
    loss = report["valid_log_loss"]
    assert loss["prior_only"] < loss["draft_baseline"]
    assert DraftModel.load(output).features == list(RATES)


@pytest.mark.parametrize("missing", ["valid", "test"])
def test_rejects_dataset_without_valid_or_test(tmp_path, missing):
    rows = [r for r in _rows(400) if r["split"] != missing]
    path = _write(tmp_path / "training.parquet", rows)
    with pytest.raises(ValueError, match="valid and test"):
        train(path, tmp_path / "draft.json")


def test_metrics_match_hand_computed_values():
    y = np.array([1.0, 0, 1, 0])
    p = np.array([0.8, 0.3, 0.25, 0.05])
    m = metrics(y, p)
    assert m["log_loss"] == pytest.approx(
        -(np.log(0.8) + np.log(0.7) + np.log(0.25) + np.log(0.95)) / 4
    )
    assert m["brier"] == pytest.approx((0.04 + 0.09 + 0.5625 + 0.0025) / 4)
    assert m["auc"] == 0.75  # The 0.25 positive ranks below the 0.3 negative.
    assert m["calibration"] == [
        {"bin": f"0.{b}-0.{b + 1}", "n": 1, "mean_predicted": q, "observed": o}
        for b, q, o in [(0, 0.05, 0.0), (2, 0.25, 1.0), (3, 0.3, 0.0), (8, 0.8, 1.0)]
    ]


def test_extreme_scores_do_not_overflow():
    model = DraftModel(HEROES, ["hero_1"], [0.0], [1.0], [1.0], 0.0, 1.0)
    assert model.predict({"hero_1": -1000}) == 0.0
    assert model.predict({"hero_1": 1000}) == 1.0
    assert auc(np.ones(3), np.array([0.2, 0.5, 0.9])) is None
