"""Draft-only win probability baseline (M2-3): L2 logistic regression on t = 0 rows."""

import argparse
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import duckdb
import numpy as np

from soulledger import config

RATES = ("counter_rate", "team0_synergy_rate", "team1_synergy_rate")
LAMBDAS = (0.01, 0.1, 1.0, 3.0, 10.0, 30.0, 100.0, 300.0, 1000.0)
MODEL_PATH = config.PROJECT_ROOT / "models" / "draft_baseline.json"


def is_draft(feature: str) -> bool:
    """Known at hero select: hero indicators and pre-match pair rates."""
    return feature.startswith("hero_") or feature in RATES


@dataclass(frozen=True)
class DraftModel:
    hero_ids: list[int]
    features: list[str]
    mean: list[float]
    scale: list[float]
    coef: list[float]
    intercept: float
    l2: float

    def __post_init__(self):
        if bad := [f for f in self.features if not is_draft(f)]:
            raise ValueError(f"Non-draft features: {bad}")

    def predict(self, vector: Mapping[str, float | None]) -> float:
        """Team0 win probability from an M2-1 vector. Ignores game-state keys."""
        z = self.intercept
        for name, mu, s, w in zip(
            self.features, self.mean, self.scale, self.coef, strict=True
        ):
            z += w * (_fill(name, vector[name]) - mu) / s
        if z >= 0:
            return 1 / (1 + math.exp(-z))
        e = math.exp(z)  # Stable for very negative z.
        return e / (1 + e)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2) + "\n")

    @classmethod
    def load(cls, path: Path = MODEL_PATH) -> "DraftModel":
        return cls(**json.loads(path.read_text()))


def _fill(name: str, value: float | None) -> float:
    # A missing pair rate means no history: treat it as even.
    return 0.5 if value is None and name in RATES else value


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return np.exp(-np.logaddexp(0, -z))


def _newton(x: np.ndarray, y: np.ndarray, l2: float) -> np.ndarray:
    """Penalized maximum likelihood. Column 0 is the unpenalized intercept."""
    w = np.zeros(x.shape[1])
    penalty = np.full(x.shape[1], l2)
    penalty[0] = 0
    for _ in range(100):
        p = _sigmoid(x @ w)
        grad = x.T @ (p - y) + penalty * w
        hess = (x.T * (p * (1 - p))) @ x + np.diag(penalty) + 1e-9 * np.eye(len(w))
        step = np.linalg.solve(hess, grad)
        w -= step
        if np.abs(step).max() < 1e-10:
            break
    return w


def fit(
    x: np.ndarray,
    y: np.ndarray,
    features: Sequence[str],
    hero_ids: Sequence[int],
    l2: float,
) -> DraftModel:
    if bad := [f for f in features if not is_draft(f)]:
        raise ValueError(f"Non-draft features: {bad}")
    mean = x.mean(axis=0)
    scale = x.std(axis=0)
    scale[scale == 0] = 1
    design = np.column_stack([np.ones(len(x)), (x - mean) / scale])
    w = _newton(design, y, l2)
    return DraftModel(
        list(hero_ids),
        list(features),
        mean.tolist(),
        scale.tolist(),
        w[1:].tolist(),
        float(w[0]),
        l2,
    )


def _predict(model: DraftModel, x: np.ndarray) -> np.ndarray:
    z = (x - model.mean) / model.scale @ np.array(model.coef) + model.intercept
    return _sigmoid(z)


def auc(y: np.ndarray, p: np.ndarray) -> float | None:
    """Mann-Whitney AUC with tied scores counted as half. None with only one class."""
    if len(np.unique(y)) < 2:
        return None
    _, inverse, counts = np.unique(p, return_inverse=True, return_counts=True)
    ranks = (np.cumsum(counts) - (counts - 1) / 2)[inverse]
    pos = y.sum()
    neg = len(y) - pos
    return float((ranks[y == 1].sum() - pos * (pos + 1) / 2) / (pos * neg))


def metrics(y: np.ndarray, p: np.ndarray) -> dict:
    q = np.clip(p, 1e-15, 1 - 1e-15)
    bins = np.minimum((p * 10).astype(int), 9)
    calibration = [
        {
            "bin": f"{b / 10:.1f}-{(b + 1) / 10:.1f}",
            "n": int((bins == b).sum()),
            "mean_predicted": float(p[bins == b].mean()),
            "observed": float(y[bins == b].mean()),
        }
        for b in range(10)
        if (bins == b).any()
    ]
    return {
        "matches": len(y),
        "log_loss": float(-np.mean(y * np.log(q) + (1 - y) * np.log(1 - q))),
        "brier": float(np.mean((p - y) ** 2)),
        "auc": auc(y, p),
        "calibration": calibration,
    }


def load_draft_rows(path: Path, features: Sequence[str]):
    """One t = 0 row per match. Row order is not relied on."""
    columns = ", ".join(
        f'coalesce("{f}", 0.5)::DOUBLE' if f in RATES else f'"{f}"::DOUBLE'
        for f in features
    )
    with duckdb.connect() as db:
        rows = db.execute(
            f"""SELECT split, team0_won::DOUBLE, {columns} FROM read_parquet(?)
                WHERE t = 0 ORDER BY match_id""",
            [str(path)],
        ).fetchall()
    split = np.array([r[0] for r in rows])
    data = np.array([r[1:] for r in rows], dtype=float).reshape(len(rows), -1)
    return {
        name: (data[split == name, 1:], data[split == name, 0])
        for name in ("train", "valid", "test")
    }


def train(dataset: Path, output: Path = MODEL_PATH) -> dict:
    """Tune L2 on valid, refit on train + valid, evaluate once on test."""
    sidecar = json.loads(dataset.with_suffix(".json").read_text())
    hero_ids = sidecar["hero_ids"]
    features = [f"hero_{h}" for h in hero_ids] + list(RATES)
    splits = load_draft_rows(dataset, features)
    (xt, yt), (xv, yv), (xs, ys) = splits["train"], splits["valid"], splits["test"]
    if not (len(yv) and len(ys)):
        raise ValueError("The dataset needs valid and test splits")

    def tuned(columns: list[int]) -> tuple[float, DraftModel]:
        """Best valid log loss over LAMBDAS, and that penalty refit on train + valid."""
        names = [features[i] for i in columns]
        loss, best = min(
            (
                metrics(
                    yv,
                    _predict(
                        fit(xt[:, columns], yt, names, hero_ids, l2), xv[:, columns]
                    ),
                )["log_loss"],
                l2,
            )
            for l2 in LAMBDAS
        )
        x = np.vstack([xt, xv])[:, columns]
        return loss, fit(x, np.concatenate([yt, yv]), names, hero_ids, best)

    rates = [features.index(f) for f in RATES]
    candidates = {
        "draft_baseline": (
            list(range(len(features))),
            *tuned(list(range(len(features)))),
        ),
        "prior_only": (rates, *tuned(rates)),
    }
    # Select on valid only; test is scored once for the report.
    selected = min(candidates, key=lambda name: candidates[name][1])
    base_rate = float(np.concatenate([yt, yv]).mean())
    report = {
        "dataset": str(dataset),
        "matches": {k: len(v[1]) for k, v in splits.items()},
        "selected": selected,
        "valid_log_loss": {name: c[1] for name, c in candidates.items()},
        "l2": {name: c[2].l2 for name, c in candidates.items()},
        "test": {
            **{
                name: metrics(ys, _predict(model, xs[:, columns]))
                for name, (columns, _, model) in candidates.items()
            },
            "base_rate": metrics(ys, np.full(len(ys), base_rate)),
        },
    }
    candidates[selected][2].save(output)
    output.with_suffix(".metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "dataset",
        type=Path,
        nargs="?",
        default=config.PROCESSED_DIR / "training.parquet",
        help="M2-2 training Parquet (default: data/processed/training.parquet)",
    )
    parser.add_argument("--output", type=Path, default=MODEL_PATH)
    args = parser.parse_args()
    report = train(args.dataset, args.output)
    print(json.dumps({k: report[k] for k in ("matches", "selected", "l2")}))
    for name, m in report["test"].items():
        print(
            f"{name:15} log loss {m['log_loss']:.4f}  Brier {m['brier']:.4f}  AUC {m['auc'] if m['auc'] is None else round(m['auc'], 4)}"
        )


if __name__ == "__main__":
    main()
