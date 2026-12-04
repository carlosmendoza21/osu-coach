"""The miss model's report (evals/MISS_MODEL.md)."""

from collections.abc import Sequence
from datetime import date

import numpy as np

from osu_coach.miss.model import Dataset, Result


def number(value: float | None, digits: int = 2) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def result_lines(r: Result) -> list[str]:
    lines = [
        f"## {r.target}",
        "",
        f"{r.count} of {r.notes} notes ({r.count / r.notes:.1%}).",
        "",
        "| Model | AUC | 95% range | Circles only | Sliders only | Log loss |",
        "|---|---|---|---|---|---|",
    ]
    for s in r.scores:
        spread = "-" if s.low is None else f"{number(s.low)} to {number(s.high)}"
        lines.append(f"| {s.name} | {number(s.auc)} | {spread} | {number(s.circles)} | "
                     f"{number(s.sliders)} | {s.log_loss:.4f} |")  # fmt: skip
    lines += [
        "",
        f"{r.scores[-1].name}'s chances against what happened, from the notes it thought "
        "safest to the riskiest:",
        "",
        "| Notes | Predicted | Happened |",
        "|---|---|---|",
    ]
    lines += [f"| {b.notes} | {b.predicted:.1%} | {b.happened:.1%} |" for b in r.calibration]
    return [*lines, ""]


def build_report(player: str, data: Dataset, results: Sequence[Result], when: date) -> str:
    maps = len(np.unique(data.maps))
    return "\n".join([
        "# Miss model",
        "",
        f"Built {when.isoformat()} by `python -m osu_coach.miss {player}` from {data.replays} of",
        f"{player}'s replays on {maps} maps. How it works: README, Miss model.",
        "",
        "Each map is predicted by a model trained on the other maps only. AUC: how often a note",
        "it happened to got a higher chance than one it didn't (0.5 is guessing, 1 is perfect).",
        "Log loss: how surprised the chances were by what happened (lower is better).",
        "'Patterns only' leaves out how far into the map a note is.",
        "",
        *[line for r in results for line in result_lines(r)],
    ])  # fmt: skip
