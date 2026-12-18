"""Offline win model checks with shuffled, unequal-length games."""

import json

import duckdb
import numpy as np
import pytest

from soulledger import baseline
from soulledger.features import Priors, snapshot
from soulledger.timeline import Timeline
from soulledger.train_win_model import (
    WinModel,
    calibration_mask,
    held_draft,
    match_weights,
    train,
)


def test_weights_and_validation_keep_games_together():
    ids = np.array([6, 1, 3, 1, 5, 6, 6])
    assert match_weights(ids) == pytest.approx([1 / 3, 0.5, 1, 0.5, 1, 1 / 3, 1 / 3])
    mask = calibration_mask(ids)
    assert set(ids[mask]) == {3, 6}
    assert set(ids[~mask]) == {1, 5}
    assert np.array_equal(calibration_mask(ids[::-1]), mask[::-1])
    with pytest.raises(ValueError, match="validation"):
        calibration_mask(np.array([1, 1]))


def test_weighted_metrics_against_repeated_rows():
    y = np.array([0, 0, 1, 1])
    p = np.array([0.2, 0.6, 0.6, 0.4])
    w = np.array([3, 2, 2, 1])
    scores = baseline.scores(y, p, w)
    assert scores == pytest.approx(baseline.scores(np.repeat(y, w), np.repeat(p, w)))
    # All three positives beat three negatives and two tie two negatives.
    assert scores["auc"] == pytest.approx(11 / 15)
    assert baseline.auc(y[:2], p[:2], w[:2]) is None


def test_held_draft_ignores_changes_after_zero():
    model = baseline.DraftModel([], ["counter_rate"], [0.5], [1], [5], 0, 0)
    ids = np.array([7, 2, 7, 2, 7])
    x = np.array([[60, 0], [0, np.nan], [120, 0], [60, 1], [0, 0.8]])
    p = held_draft(model, ["time_s", "counter_rate"], ids, x)
    assert p[ids == 7] == pytest.approx(model.predict({"counter_rate": 0.8}))
    assert p[ids == 2] == pytest.approx(0.5)
    with pytest.raises(ValueError, match="one draft"):
        held_draft(model, ["time_s", "counter_rate"], ids[:-1], x[:-1])


@pytest.fixture
def games(tmp_path, match_rows):
    heroes = tuple(range(1, 45))
    state = Timeline(match_rows, item_ids=[]).state_at(0)
    draft = snapshot(state, 0, Priors(0, {}, {}, {}, heroes))
    path = tmp_path / "games.parquet"
    path.with_suffix(".json").write_text(json.dumps({"hero_ids": heroes}))

    fixed = {k: v for k, v in draft.items() if k not in ("time_s", "net_worth_diff")}

    def write(flip_test=False, overlap=False):
        with duckdb.connect() as db:
            db.execute(
                """
                COPY (
                    SELECT i AS match_id, t, unnest(?),
                        t AS time_s,
                        CASE WHEN t > 0 THEN IF(i % 5 < 2, 100, -100) END AS net_worth_diff,
                        ((i % 5 < 2) != (i % 7 = 0)) != (? AND i >= 500) AS team0_won,
                        CASE WHEN i >= 500 THEN 'test'
                             WHEN i >= 400 OR (? AND i = 0 AND t = 0) THEN 'valid'
                             ELSE 'train' END AS split,
                        i % 7 AS future_metadata
                    FROM range(600) AS games(i) CROSS JOIN unnest([0,60,600,1500]) AS times(t)
                    WHERE t < 1500 OR i % 2 = 0 ORDER BY t DESC, i
                ) TO ? (FORMAT PARQUET)
                """,
                [fixed, flip_test, overlap, str(path)],
            )
        return path

    return write, draft


def test_train_round_trip_and_test_isolation(games, tmp_path):
    write, draft = games
    path = tmp_path / "win.json"
    report = train(write(), path)
    model = WinModel.load(path)
    assert model.hero_ids == list(range(1, 45))
    assert set(model.booster.feature_name()) == draft.keys()
    assert report["matches"] == {"train": 400, "valid": 100, "test": 100}
    assert set(report["validation"]) == {"row", "match"}
    assert report["test"]["win_model"]["row"]["auc"] > 0.7
    assert set(report["phase_log_loss"]) == {"Draft", "Early", "Mid", "Late"}
    for key in ("win_model", "baseline"):
        assert (
            report["phase_log_loss"]["Draft"][key]
            == report["test"][key]["draft"]["log_loss"]
        )
    with pytest.raises(ValueError, match="catalog"):
        model.predict(draft | {"team0_neutral_kills": None})
    assert report["test"]["baseline"]["draft"] == pytest.approx(
        report["test"]["baseline"]["match"]
    )
    assert [sum(b["n"] for b in bins) for bins in report["calibration"].values()] == [
        100,
        100,
        100,
        50,
    ]
    assert json.loads(path.with_suffix(".metrics.json").read_text()) == report
    assert 0 < model.predict(draft) < 1
    # All drafts in the fixture have the same vector. The saved model must
    # reproduce the exact calibrated probability used for the report.
    observed = np.array([((i % 5 < 2) != (i % 7 == 0)) for i in range(500, 600)])
    assert report["test"]["win_model"]["draft"] == pytest.approx(
        baseline.scores(observed.astype(float), np.full(100, model.predict(draft)))
    )
    vector = draft | {"time_s": 600, "net_worth_diff": 100}
    assert model.predict(vector) > model.predict(vector | {"net_worth_diff": -100})
    assert model.predict(vector) == model.predict(dict(reversed(vector.items())))
    second = tmp_path / "copy.json"
    model.save(second)
    assert WinModel.load(second).predict(vector) == model.predict(vector)
    with pytest.raises(ValueError, match="catalog"):
        model.predict(draft | {"hero_1234": 1})
    flipped = train(write(flip_test=True), second)
    assert flipped["test"] != report["test"]
    assert flipped["validation"] == report["validation"]
    assert WinModel.load(second).predict(vector) == model.predict(vector)


def test_load_rejects_mismatched_hero_catalog(games, tmp_path):
    write, _ = games
    path = tmp_path / "win.json"
    train(write(), path)
    saved = json.loads(path.read_text())
    saved["hero_ids"][-1] = 1234  # Same width, different hero from the booster.
    path.write_text(json.dumps(saved))
    with pytest.raises(
        ValueError, match="Model features disagree with the pinned catalog"
    ):
        WinModel.load(path)


def test_reject_split_overlap(games, tmp_path):
    write, _ = games
    with pytest.raises(ValueError, match="one split"):
        train(write(overlap=True), tmp_path / "win.json")
