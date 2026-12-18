"""Train and calibrate one Team0 win model from draft through late game."""

import argparse
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import duckdb
import lightgbm as lgb
import numpy as np

from soulledger import baseline, config
from soulledger.features import OBJECTIVES

MODEL_PATH = config.PROJECT_ROOT / "models" / "win_model.json"
THREADS = 4


def feature_names(heroes: list[int]) -> list[str]:
    """Allow only M2-1 inputs, even if the export gains new metadata."""
    stats = [
        "net_worth",
        "kills",
        "deaths",
        "kd",
        "cs",
        "denies",
        "level",
        "assists",
    ]
    team = [
        *stats,
        *OBJECTIVES.values(),
        *(f"sample_age_s_{i}" for i in range(1, 7)),
        *(f"tier_{i}" for i in range(1, 6)),
        "item_souls",
    ]
    return [
        "time_s",
        "at_sample",
        *baseline.RATES,
        *(f"hero_{h}" for h in heroes),
        *(f"{stat}_diff" for stat in stats),
        *(f"team{i}_{name}" for i in (0, 1) for name in team),
    ]


@dataclass
class WinModel:
    booster: lgb.Booster
    hero_ids: list[int]
    intercept: float
    slope: float

    def probabilities(self, x: np.ndarray) -> np.ndarray:
        raw = self.booster.predict(x, raw_score=True, num_threads=THREADS)
        return baseline.sigmoid(self.intercept + self.slope * raw)

    def ordered_row(self, vector: Mapping[str, float | None]) -> np.ndarray:
        """Reorder an M2-1 vector and pass missing values to LightGBM as NaN."""
        names = self.booster.feature_name()
        if vector.keys() != set(names):
            raise ValueError("Snapshot features do not match the pinned model catalog")
        return np.array([[vector[name] for name in names]], dtype=float)

    def predict(self, vector: Mapping[str, float | None]) -> float:
        return float(self.probabilities(self.ordered_row(vector))[0])

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Native LightGBM text includes the ordered feature names.
        path.write_text(
            json.dumps(
                {
                    "booster": self.booster.model_to_string(),
                    "hero_ids": self.hero_ids,
                    "intercept": self.intercept,
                    "slope": self.slope,
                }
            )
            + "\n"
        )

    @classmethod
    def load(cls, path: Path = MODEL_PATH) -> "WinModel":
        data = json.loads(path.read_text())
        booster = lgb.Booster(model_str=data.pop("booster"))
        if booster.feature_name() != feature_names(data["hero_ids"]):
            raise ValueError("Model features disagree with the pinned catalog")
        return cls(booster, **data)


def _read(path: Path, split: str, names: list[str]):
    # Keep training memory bounded on an 8 GB laptop. Release each column as
    # it moves into the contiguous matrix. Preserve full precision for evaluation.
    dtype = "FLOAT" if split == "train" else "DOUBLE"
    columns = ", ".join(f'"{name}"::{dtype} AS "{name}"' for name in names)
    with duckdb.connect(config={"threads": THREADS}) as db:
        data = db.execute(
            f"""SELECT match_id, team0_won::FLOAT AS y, {columns}
                FROM read_parquet(?) WHERE split = ?""",
            [str(path), split],
        ).fetchnumpy()
    ids, y = data.pop("match_id"), data.pop("y")
    if not len(ids):
        raise ValueError(f"Empty {split} split")
    x = np.empty((len(ids), len(names)), dtype=data[names[0]].dtype, order="F")
    for i, name in enumerate(names):
        x[:, i] = np.ma.filled(data.pop(name), np.nan)
    return ids, x, y


def match_weights(ids: np.ndarray) -> np.ndarray:
    """Equal total weight for every match, independent of Parquet row order."""
    _, index, counts = np.unique(ids, return_inverse=True, return_counts=True)
    return 1 / counts[index]


def calibration_mask(ids: np.ndarray) -> np.ndarray:
    """Alternate sorted validation match IDs, keeping whole games together."""
    unique, index = np.unique(ids, return_inverse=True)
    if len(unique) < 2:
        raise ValueError("Need at least two validation matches")
    return index % 2 == 1


def _fit(path: Path, heroes: list[int]) -> tuple[WinModel, dict]:
    names = feature_names(heroes)
    ids, x, y = _read(path, "train", names)
    train = lgb.Dataset(x, label=y, feature_name=names)
    weights = match_weights(ids)
    counts = {"train": len(ids)}
    del x, y, ids

    ids, x, y = _read(path, "valid", names)
    cal = calibration_mask(ids)
    if len(np.unique(y[cal])) < 2:
        raise ValueError("Calibration requires both winners")
    stop = train.create_valid(x[~cal], label=y[~cal])
    counts.update(
        valid=len(ids), selection=int((~cal).sum()), calibration=int(cal.sum())
    )
    params = dict(
        objective="binary",
        metric="binary_logloss",
        learning_rate=0.08,
        num_leaves=15,
        min_data_in_leaf=200,
        num_threads=THREADS,
        force_col_wise=True,
        deterministic=True,
        verbosity=-1,
    )
    candidates = {}
    validation = {}
    for key, weight in (("row", None), ("match", weights / weights.mean())):
        # Reuse the training bins. The validation objective stays per snapshot.
        train.set_weight(weight)
        booster = lgb.train(
            params,
            train,
            num_boost_round=1000,
            valid_sets=[stop],
            callbacks=[lgb.early_stopping(20, verbose=False)],
        )
        p = booster.predict(x[~cal], num_threads=THREADS)
        candidates[key] = booster
        validation[key] = {
            "trees": booster.best_iteration,
            "row": baseline.scores(y[~cal], p),
            "match": baseline.scores(y[~cal], p, match_weights(ids[~cal])),
        }
    selected = min(validation, key=lambda k: validation[k]["row"]["log_loss"])
    best = candidates[selected]
    raw = best.predict(x[cal], raw_score=True, num_threads=THREADS)
    intercept, slope = baseline.newton(
        np.column_stack([np.ones(len(raw)), raw]), y[cal], l2=0
    )
    return WinModel(best, heroes, float(intercept), float(slope)), {
        "rows": counts,
        "validation": validation,
        "selected": selected,
    }


def held_draft(
    model: baseline.DraftModel, names: list[str], ids: np.ndarray, x: np.ndarray
) -> np.ndarray:
    """Broadcast exactly one draft prediction to all snapshots of each match."""
    draft = x[:, names.index("time_s")] == 0
    matches, inverse = np.unique(ids, return_inverse=True)
    if not np.array_equal(np.sort(ids[draft]), matches):
        raise ValueError("Expected one draft per match")
    columns = [names.index(name) for name in model.features]
    values = x[draft][:, columns]
    p = np.empty(len(matches))
    p[inverse[draft]] = baseline.predict_rows(model, np.nan_to_num(values, nan=0.5))
    return p[inverse]


def train(dataset: Path, output: Path = MODEL_PATH) -> dict:
    heroes = json.loads(dataset.with_suffix(".json").read_text())["hero_ids"]
    with duckdb.connect() as db:
        rows = db.read_parquet(str(dataset))
        if {c for c in rows.columns if c.startswith("hero_")} != {
            f"hero_{h}" for h in heroes
        }:
            raise ValueError("Dataset heroes disagree with the pinned catalog")
        if db.execute(
            """
            SELECT match_id FROM read_parquet(?) GROUP BY match_id
            HAVING count(DISTINCT split) != 1 OR countif(t = 0) != 1
               OR bool_or(time_s != t) OR count(DISTINCT team0_won) != 1
            LIMIT 1
        """,
            [str(dataset)],
        ).fetchone():
            raise ValueError("Expected consistent snapshots and one split per match")
    model, report = _fit(dataset, heroes)
    model.save(output)

    # Refit M2-3 on the same chronological splits for the head-to-head comparison.
    draft_path = output.with_suffix(".draft.json")
    benchmark = baseline.train(dataset, draft_path)
    names = model.booster.feature_name()
    ids, x, y = _read(dataset, "test", names)
    report["rows"]["test"] = len(ids)
    report["matches"] = benchmark["matches"]
    report["baseline"] = benchmark["selected"]
    predictions = {
        "win_model": model.probabilities(x),
        "baseline": held_draft(baseline.DraftModel.load(draft_path), names, ids, x),
    }
    t = x[:, names.index("time_s")]
    weights = match_weights(ids)
    report["test"] = {
        key: {
            "draft": baseline.scores(y[t == 0], p[t == 0]),
            "row": baseline.scores(y, p),
            "match": baseline.scores(y, p, weights),
        }
        for key, p in predictions.items()
    }
    phases = {
        "Draft": t == 0,
        "Early": (t > 0) & (t < 600),
        "Mid": (t >= 600) & (t < 1500),
        "Late": t >= 1500,
    }
    report["phase_log_loss"] = {}
    report["calibration"] = {}
    for phase, mask in phases.items():
        if not mask.any():
            report["calibration"][phase] = []
            continue
        metrics = baseline.metrics(y[mask], predictions["win_model"][mask])
        report["calibration"][phase] = metrics["calibration"]
        report["phase_log_loss"][phase] = {
            "win_model": metrics["log_loss"],
            "baseline": baseline.scores(y[mask], predictions["baseline"][mask])[
                "log_loss"
            ],
        }
    output.with_suffix(".metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "dataset",
        type=Path,
        nargs="?",
        default=config.PROCESSED_DIR / "training.parquet",
    )
    parser.add_argument("--output", type=Path, default=MODEL_PATH)
    args = parser.parse_args()
    report = train(args.dataset, args.output)
    print(json.dumps({k: v for k, v in report.items() if k != "calibration"}, indent=2))


if __name__ == "__main__":
    main()
