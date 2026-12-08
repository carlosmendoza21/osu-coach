"""A player's miss model as the app keeps it, and the reasons the coach tells them.

The model itself (XGBoost) is trained offline, by `python -m osu_coach.miss`; what the app
needs from it is saved in the database as plain data (MissModel): how well it predicted on
maps it hadn't seen, and each feature's effect. This module needs no machine learning.

A reason is told only when it can be trusted a little: the model predicted misses better
than guessing (the low end of its AUC's range over 0.5), the feature was among the top in
most of the leave-one-map-out models, it moves the odds by a fifth or more, and enough
notes show it. And only once: of features that say the same thing (time since the last
note, in ms or in beats), only the strongest is told.
"""

import math
from collections.abc import Callable

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from osu_coach.models import MissModelRow

MIN_LOW_AUC = 0.5
MIN_ODDS = 1.2
MIN_NOTES = 100
MAX_REASONS = 3

# Features that say the same thing another way: the coach tells only the strongest of each.
IDEAS = {
    "gap_ms": "time before", "beat_fraction": "time before", "free_ms": "time before",
    "speed": "time before",
}  # fmt: skip


class SavedRange(BaseModel):
    low: float | None  # None: notes where the feature isn't defined
    high: float | None
    notes: int
    odds: float  # how notes in this range move the odds of a miss
    rate: float  # how often they were missed


class SavedEffect(BaseModel):
    feature: str
    importance: float
    steady: int  # among the top in this many of the leave-one-map-out models
    models: int
    ranges: list[SavedRange]


class MissModel(BaseModel):
    """What the app keeps of a player's miss model."""

    replays: int
    maps: int
    notes: int
    missed: int
    auc: float
    auc_low: float
    auc_high: float
    effects: list[SavedEffect]  # most important first


class MissReason(BaseModel):
    """One reason in the coach's report: a kind of note this player misses more."""

    feature: str
    text: str  # "Notes 66 to 162 ms after the last one: 3.3% of 1291 missed (x1.36 the odds)."
    odds: float
    rate: float
    notes: int


async def load_model(session: AsyncSession, osu_id: int) -> MissModel | None:
    """A player's saved miss model, if one has been trained."""
    row = await session.get(MissModelRow, osu_id)
    if row is None:
        return None
    return MissModel(
        replays=row.replays, maps=row.maps, notes=row.notes, missed=row.missed,
        auc=row.auc, auc_low=row.auc_low, auc_high=row.auc_high,
        effects=[SavedEffect.model_validate(e) for e in row.effects],
    )  # fmt: skip


# ---------- Words ----------


def ms(v: float) -> str:
    return f"{v:.0f} ms"


def diameters(v: float) -> str:
    return f"{v:.1f} diameters"


def yes_no(v: float) -> str:
    return "yes" if v else "no"


# What each feature is called, and how its values are written.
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

# How the coach names the notes in a range: "{}" is the range.
NOTES: dict[str, str] = {
    "travel": "Notes after a move of {}",
    "free_ms": "Notes with {} to get to them",
    "gap_ms": "Notes {} after the last one",
    "speed": "Moves needing {}",
    "angle": "Moves that turn at {}",
    "run": "Quick notes {} in a row",
    "beat_fraction": "Notes {} after the last one",
    "next_gap_ms": "Notes {} before the next one",
    "next_travel": "Notes just before a move of {}",
    "bpm": "Notes at {} BPM",
    "approach_ms": "Notes with an approach time of {}",
    "window_ms": "Notes with a 300 window of {}",
    "radius_px": "Circles of radius {}",
    "progress": "Notes {} of the way into a map",
}
YES_NO_NOTES = {
    "slider": ("Circles", "Slider heads"),
    "after_slider": ("Notes not right after a slider", "Notes right after a slider"),
}


def range_text(feature: str, low: float | None, high: float | None) -> str:
    """ "162 to 176 ms", "0 ms", or "none" for notes without a value (the first note,
    either side of a spinner)."""
    if low is None or high is None or math.isnan(low) or math.isnan(high):
        return "none"
    write = LABELS[feature][1]
    a, b = write(low), write(high)
    if a == b:
        return a
    number, _, unit = a.partition(" ")
    if unit and b.endswith(" " + unit):  # "0.5 to 1.5 diameters", not the unit twice
        return f"{number} to {b}"
    return f"{a} to {b}"


def notes_text(feature: str, r: SavedRange) -> str:
    if feature in YES_NO_NOTES:
        return YES_NO_NOTES[feature][int(bool(r.low))]
    return NOTES[feature].format(range_text(feature, r.low, r.high))


# ---------- Which reasons ----------


def coaching_reasons(model: MissModel | None) -> list[MissReason]:
    """The kinds of notes this player misses more, the strongest first, when the model
    can be trusted with them (see the module's docstring). None for no model."""
    if model is None or model.auc_low <= MIN_LOW_AUC:
        return []
    reasons = []
    for e in model.effects:
        if e.steady * 2 <= e.models:
            continue
        known = [r for r in e.ranges if r.low is not None]
        if not known:
            continue
        risk = max(known, key=lambda r: r.odds)
        if risk.odds < MIN_ODDS or risk.notes < MIN_NOTES:
            continue
        text = (f"{notes_text(e.feature, risk)}: {risk.rate:.1%} of {risk.notes} missed "
                f"(x{risk.odds:.2f} the odds).")  # fmt: skip
        reasons.append(MissReason(feature=e.feature, text=text, odds=risk.odds,
                                  rate=risk.rate, notes=risk.notes))  # fmt: skip
    strongest: dict[str, MissReason] = {}
    for r in sorted(reasons, key=lambda r: -r.odds):
        strongest.setdefault(IDEAS.get(r.feature, r.feature), r)
    return list(strongest.values())[:MAX_REASONS]
