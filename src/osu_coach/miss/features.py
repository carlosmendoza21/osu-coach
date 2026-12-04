"""What the miss model knows about a note, and what it predicts.

Everything here is known before the note is played: where it is, how long there is to get
there, what comes next. Nothing about how the play is going (a miss just before, say), so
the model says something about the map's patterns, not about the play.

Times are real time (DT's 150 ms of song time is 100 ms), distances are in circle
diameters, so a feature means the same whatever the mods and circle size.
"""

import math
from collections.abc import Sequence
from dataclasses import astuple, dataclass, fields

from osu_coach.difficulty import Conditions
from osu_coach.osufile import OsuFile
from osu_coach.patterns import STREAM_BEAT_FRACTION, TIMING_MARGIN, object_features, timing_at
from osu_coach.stacking import end_position

MIN_TRAVEL_MS = 20.0  # notes can start before a slider has ended; don't divide by ~0


@dataclass(frozen=True)
class NoteFeatures:
    """One circle or slider head. NaN where it isn't defined (first note, after a spinner)."""

    travel: float  # diameters from where the last note ended (a slider's end, not its head)
    free_ms: float  # time from the last note's end to this one
    gap_ms: float  # time from the last note's start
    speed: float  # diameters a second to get there in the free time
    angle: float  # degrees between the last two moves: 180 straight on, 0 straight back
    slider: float  # 1 for a slider's head, 0 for a circle
    after_slider: float
    run: float  # notes in a row a quarter beat apart or less, up to this one
    beat_fraction: float  # the gap as a share of a beat
    next_gap_ms: float  # time from this note's start to the next one's
    next_travel: float  # diameters from this note's end to the next one
    bpm: float
    approach_ms: float  # how long the note is on screen before its time
    window_ms: float  # how far off a 300 may be
    radius_px: float
    progress: float  # how far into the map, 0 to 1


FEATURES = [f.name for f in fields(NoteFeatures)]
NAN = math.nan


def note_features(osu: OsuFile, conditions: Conditions) -> dict[int, NoteFeatures]:
    """The features of every circle and slider head, by its place in the map."""
    objects, rate = osu.hit_objects, conditions.rate
    if not objects:
        return {}
    patterns = object_features(osu)
    diameter = 2 * conditions.radius
    start, length = objects[0].time_ms, objects[-1].time_ms - objects[0].time_ms
    out: dict[int, NoteFeatures] = {}
    run = 0
    for i, (h, p) in enumerate(zip(objects, patterns, strict=True)):
        beat, _ = timing_at(osu.timing_points, h.time_ms)
        gap = p.time_since_prev_ms
        quick = gap is not None and gap <= beat * STREAM_BEAT_FRACTION * TIMING_MARGIN
        run = run + 1 if quick and h.kind != "spinner" else 0
        if h.kind == "spinner":
            continue

        prev = objects[i - 1] if i else None
        after = objects[i + 1] if i + 1 < len(objects) else None
        free = (h.time_ms - patterns[i - 1].end_time_ms) / rate if prev else NAN
        travel = next_travel = NAN
        if prev and prev.kind != "spinner":
            travel = math.dist(end_position(prev), (h.x, h.y)) / diameter
        if after and after.kind != "spinner":
            next_travel = math.dist(end_position(h), (after.x, after.y)) / diameter
        out[i] = NoteFeatures(
            travel=travel,
            free_ms=free,
            gap_ms=gap / rate if gap is not None else NAN,
            speed=travel / max(free, MIN_TRAVEL_MS) * 1000,
            angle=p.angle if p.angle is not None else NAN,
            slider=float(h.kind == "slider"),
            after_slider=float(prev is not None and prev.kind == "slider"),
            run=float(run),
            beat_fraction=gap / beat if gap is not None else NAN,
            next_gap_ms=(after.time_ms - h.time_ms) / rate if after else NAN,
            next_travel=next_travel,
            bpm=60_000 / beat * rate,
            approach_ms=conditions.preempt_ms / rate,
            window_ms=conditions.windows.great / rate,
            radius_px=conditions.radius,
            progress=(h.time_ms - start) / length if length else 0.0,
        )
    return out


def press_results(error_ms: int | None, conditions: Conditions) -> tuple[bool, bool]:
    """Whether the press missed the note, and whether it was outside the 300 window.

    About the press, not osu!'s result, so circles and slider heads mean the same: stable
    gives a slider a 300 however late its head was hit, and rarely a miss.
    """
    if error_ms is None or abs(error_ms) > conditions.windows.meh:
        return True, True
    return False, abs(error_ms) > conditions.windows.great


def row(features: NoteFeatures) -> Sequence[float]:
    return astuple(features)
