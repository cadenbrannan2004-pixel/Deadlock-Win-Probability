"""Render the win model's test reliability diagrams from saved calibration bins."""

import json
from pathlib import Path

from matplotlib.figure import Figure
from matplotlib.ticker import PercentFormatter

ROOT = Path(__file__).resolve().parents[1]
TIMES = {"Draft": "0:00", "Early": "1–9 min", "Mid": "10–24 min", "Late": "25+ min"}


def plot(phase: str, bins: list[dict], output: Path) -> None:
    fig = Figure(figsize=(5, 5.8), layout="constrained")
    ax, hist = fig.subplots(2, sharex=True, height_ratios=(4, 1))
    n = sum(b["n"] for b in bins)
    ax.set_title(
        f"{phase}   /   {TIMES[phase]}     •     {n:,} test snapshots",
        loc="left",
        pad=12,
    )
    ax.plot(
        [0, 1], [0, 1], color="#8896a5", linestyle="--", label="Perfect calibration"
    )
    for b in bins:
        ax.scatter(
            b["mean_predicted"],
            b["observed"],
            s=45,
            color="#006b70",
            facecolors="none" if b["n"] < 50 else "#006b70",
            zorder=3,
        )
    ax.scatter(
        [],
        [],
        s=45,
        edgecolors="#006b70",
        facecolors="none",
        label="Fewer than 50 snapshots in bin",
    )
    ax.legend(loc="upper left", frameon=False, fontsize=9)
    ax.set(ylim=(-0.02, 1.02), xlim=(0, 1), ylabel="Observed Team0 win rate")
    ax.yaxis.set_major_formatter(PercentFormatter(1))
    hist.bar(
        [float(b["bin"].split("-")[0]) + 0.05 for b in bins],
        [b["n"] for b in bins],
        width=0.092,
        color="#489a9c",
    )
    hist.set(xlabel="Predicted Team0 win probability", ylabel="Rows")
    hist.xaxis.set_major_formatter(PercentFormatter(1))
    for panel in (ax, hist):
        panel.spines[["right", "top"]].set_visible(False)
        panel.grid(color="#e4eaf0")
        panel.set_axisbelow(True)
    fig.savefig(output, dpi=170)


if __name__ == "__main__":
    report = json.loads((ROOT / "models/win_model.metrics.json").read_text())
    directory = ROOT / "docs/calibration"
    directory.mkdir(exist_ok=True)
    for phase, bins in report["calibration"].items():
        plot(phase, bins, directory / f"{phase.lower()}.png")
