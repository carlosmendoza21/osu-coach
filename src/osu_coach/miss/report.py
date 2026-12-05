"""The miss model's report (evals/MISS_MODEL.md)."""

import math
from collections.abc import Callable, Sequence
from datetime import date

import numpy as np

from osu_coach.miss.explain import TOP, Effect, Range
from osu_coach.miss.model import Dataset, Result


def ms(v: float) -> str:
    return f"{v:.0f} ms"


def diameters(v: float) -> str:
    return f"{v:.1f} diameters"


def yes_no(v: float) -> str:
    return "yes" if v else "no"


# What each feature is called in the report, and how its values are written.
LABELS: dict[str, tuple[str, Callable[[float], str]]] = {
    "travel": ("Distance from the last note", diameters),
    "free_ms": ("Time to get there", ms),
    "gap_ms": ("Time since the last note", ms),
    "speed": ("Speed needed", lambda v: f"{v:.0f} diameters/s"),
    "angle": ("Angle between the moves", lambda v: f"{v:.0f}°"),
    "slider": ("A slider's head", yes_no),
    "after_slider": ("Right after a slider", yes_no),
    "run": ("Quick notes in a row", lambda v: f"{v:.0f}"),
    "beat_fraction": ("Time since the last note, in beats", lambda v: f"{v:.2f} beats"),
    "next_gap_ms": ("Time to the next note", ms),
    "next_travel": ("Distance to the next note", diameters),
    "bpm": ("BPM", lambda v: f"{v:.0f}"),
    "approach_ms": ("Approach time", ms),
    "window_ms": ("300 window", ms),
    "radius_px": ("Circle radius", lambda v: f"{v:.1f} px"),
    "progress": ("How far into the map", lambda v: f"{v:.0%}"),
}


def range_text(feature: str, r: Range) -> str:
    """ "162 to 176 ms", "0 ms", or "none" for notes without a value (the first note,
    either side of a spinner)."""
    if math.isnan(r.low):
        return "none"
    write = LABELS[feature][1]
    low, high = write(r.low), write(r.high)
    if low == high:
        return low
    number, _, unit = low.partition(" ")
    if unit and high.endswith(" " + unit):  # "0.5 to 1.5 diameters", not the unit twice
        return f"{number} to {high}"
    return f"{low} to {high}"


def effect_lines(effects: Sequence[Effect]) -> list[str]:
    steady = [e for e in effects if e.steady * 2 > e.models]
    lines = [
        "## Why: what the model looks at (missed notes)",
        "",
        "SHAP values from the model trained on every note: how much each feature moved each",
        "note's chance, as a factor on the odds (x1.5: half as likely again). A feature is",
        f"steady when it's among the {TOP} that matter most in over half of the models trained",
        "with one map left out: importance that hangs on one map isn't steady. Steady isn't",
        "meaningful by itself (the models share most of their notes): look at how much the",
        "odds move too. This says what the model uses, not what causes misses: a feature can",
        "stand in for another that goes with it.",
        "",
        "| Feature | Importance | Among the top | Safest notes (how many) "
        "| Riskiest notes (how many) |",
        "|---|---|---|---|---|",
    ]
    for e in effects:
        name = LABELS[e.feature][0]
        safe, risk = e.safest, e.riskiest
        lines.append(
            f"| {name} | {e.importance:.3f} | {e.steady} of {e.models} | "
            f"{range_text(e.feature, safe)} ({safe.notes}): x{safe.odds:.2f} | "
            f"{range_text(e.feature, risk)} ({risk.notes}): x{risk.odds:.2f} |"
        )
    for e in steady:
        lines += [
            "",
            f"### {LABELS[e.feature][0]}",
            "",
            "| Notes | Count | Odds of a miss | Missed |",
            "|---|---|---|---|",
        ]
        lines += [f"| {range_text(e.feature, r)} | {r.notes} | x{r.odds:.2f} | {r.rate:.1%} |"
                  for r in e.ranges]  # fmt: skip
    return [*lines, ""]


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


def build_report(player: str, data: Dataset, results: Sequence[Result], when: date,
                 effects: Sequence[Effect] = ()) -> str:  # fmt: skip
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
        *(effect_lines(effects) if effects else []),
    ])  # fmt: skip
