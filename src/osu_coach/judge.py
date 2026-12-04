"""Judge a replay hit by hit: which press hit which circle, when, and with what result.

Two sets of rules, by where the replay was played:
- osu!lazer (without the Classic mod): every circle and slider head is judged like a
  circle (300/100/50/miss by timing), and that's the slider's result. Ticks and tails only
  affect combo.
- osu!stable: a slider's head isn't judged by its timing, only hit or not. Its result is
  how much of it was followed: the head, each tick, each repeat and its end (checked 36 ms
  before the end, as stable does). All of them: 300; at least half: 100; any: 50; none:
  a miss. A part is followed if a key is held and the cursor is on the ball (within 2.4
  radii once following, within 1 to start).
Spinners, in both: the rotations made against the rotations the map's OD asks for.

How a press is judged, as lazer does it (stable is the same for circles and heads):
- A press is a key going down: either "left" (M1 or K1) or "right" (M2 or K2). Pressing
  K1 while M1 is held isn't a new press, since both are "left".
- It goes to the earliest unjudged circle that has appeared and is under the cursor.
- Its timing gives the result (difficulty.HitWindows.result). Too early to count, and
  the press is used up without a result (the circle shakes).
- Note lock: while an earlier circle is still waiting to be hit, a press on a later one
  only counts once the earlier one's time has come; before that it shakes. A hit then
  misses every earlier circle still waiting.
- A circle not hit by the end of its 50 window is a miss.
"""

import math
from bisect import bisect_left
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from osu_coach.difficulty import Conditions, HitResult, difficulty_range
from osu_coach.osrfile import Frame
from osu_coach.osufile import HitObject, OsuFile
from osu_coach.patterns import end_time_ms, timing_at
from osu_coach.slider_path import slider_path
from osu_coach.stacking import stack_heights, stack_offset

PLAYFIELD_HEIGHT = 384
SPINNER_CENTRE = (256.0, 192.0)
LEFT = 1 | 4  # M1, K1 (K1 also sets M1's bit)
RIGHT = 2 | 8  # M2, K2
# Maps in file formats before v5 play 24 ms later than their written times (osu! adds it
# when loading them; lazer's LegacyBeatmapDecoder does the same).
EARLY_FORMAT_OFFSET_MS = 24
LEGACY_LAST_TICK_OFFSET_MS = 36  # stable checks a slider's end this long before it
FOLLOW_RADIUS = 2.4  # how far from the ball, in circle radii, following keeps counting
TICK_END_MARGIN_MS = 10  # no tick this close to a span's end (lazer's SliderEventGenerator)
MAX_SPIN_PER_MS = 477 / 60 * 2 * math.pi / 1000  # osu!'s top spin speed: 477 rpm
STABLE_LOCK_LENIENCY_MS = 3  # stable's note lock lets a slightly unsnapped note through
# stable misses a circle once it's more than its 50 window (a whole number of ms) late, and
# handles presses before that: for 2 ms after our window ends, it still locks the next note.
STABLE_LATE_MISS_MS = 2
STABLE_LOCK_LOOKBACK_MS = 60_000  # nothing ending this long before a note can still block it


@dataclass(frozen=True)
class Judgement:
    idx: int  # the hit object's place in the map, from 0
    kind: str  # "circle", "slider" or "spinner"
    time_ms: int  # when it should be hit (song time, offset applied)
    result: HitResult
    hit_ms: int | None = None  # when the press that hit it (or its head) came; None if never
    error_ms: int | None = None  # hit_ms - time_ms: negative is early
    distance_px: float | None = None  # cursor to circle center at the hit (aim error)
    forced: bool = False  # missed because a later circle was hit first (note lock)


@dataclass
class _Target:
    idx: int
    kind: str
    time_ms: int
    x: float
    y: float
    obj: HitObject
    order: int  # its place among the targets
    end_ms: int  # when it ends (a slider's end; a circle's own time)
    judgement: Judgement | None = None


# ---------- Sliders: where the ball is, and when it must be followed ----------


@dataclass(frozen=True)
class SliderTimeline:
    start_ms: float
    span_ms: float  # one pass along the path
    spans: int
    ball: Callable[[float], tuple[float, float]]  # where the ball is at a time
    parts: tuple[float, ...]  # when each tick, repeat and the end must be followed

    @property
    def end_ms(self) -> float:
        return self.start_ms + self.span_ms * self.spans


def slider_timeline(osu: OsuFile, obj: HitObject, offset: int = 0, flip_y: bool = False,
                    shift: float = 0.0) -> SliderTimeline:  # fmt: skip
    """A slider's ball over time, and its ticks, repeats and end, as lazer's
    SliderEventGenerator places them for a stable map (its end 36 ms early)."""
    d = osu.difficulty
    beat_length, speed = timing_at(osu.timing_points, obj.time_ms)
    scoring_distance = 100 * d.slider_multiplier * speed  # px per beat
    velocity = scoring_distance / beat_length  # px per ms
    # Before format v8, ticks come every beat whatever the slider's speed.
    tick_distance = scoring_distance / d.slider_tick_rate
    if osu.format_version < 8:
        tick_distance /= speed
    length = obj.length
    path = slider_path(obj.curve_type or "B", ((obj.x, obj.y), *obj.curve_points), length)
    start = obj.time_ms + offset
    span = length / velocity if velocity > 0 else 0.0

    def ball(t: float) -> tuple[float, float]:
        progress = min(max((t - start) / span, 0.0), float(obj.slides)) if span > 0 else 0.0
        n = min(int(progress), obj.slides - 1)
        frac = progress - n
        x, y = path.position_at((1 - frac if n % 2 else frac) * length)
        # Flipped by HR first, then moved by its stack, as osu! does.
        return (x + shift, (PLAYFIELD_HEIGHT - y if flip_y else y) + shift)

    parts: list[float] = []
    tick_distance = min(max(tick_distance, 0.0), length)
    min_from_end = velocity * TICK_END_MARGIN_MS
    for n in range(obj.slides):
        span_start = start + n * span
        ticks = []
        dist = tick_distance
        while tick_distance > 0 and dist <= length and dist < length - min_from_end:
            progress = dist / length
            ticks.append(span_start + (1 - progress if n % 2 else progress) * span)
            dist += tick_distance
        parts += sorted(ticks)
        if n < obj.slides - 1:
            parts.append(span_start + span)  # a repeat
    final_span_start = start + (obj.slides - 1) * span
    parts.append(max(start + span * obj.slides / 2,
                     final_span_start + span - LEGACY_LAST_TICK_OFFSET_MS))  # fmt: skip
    return SliderTimeline(start, span, obj.slides, ball, tuple(parts))


def followed_parts(frames: Sequence[Frame], times: Sequence[int], line: SliderTimeline,
                   radius: float) -> list[bool]:  # fmt: skip
    """Which of a slider's parts (ticks, repeats, the end) were followed: a key held and
    the cursor on the ball at each part's time.

    A replay has a frame every 15 ms or so, and whenever a key changes, so the cursor is
    taken to move straight from one frame to the next. osu!'s clock is in whole ms: a part
    due at 1000.4 is checked at 1001. The key must be down already before the part, and
    still down then (a press or release in that very ms doesn't count as following).
    """
    following = False
    out: list[bool] = []
    prev: Frame | None = None

    def on_ball(t: float, x: float, y: float, keys: int) -> bool:
        reach = radius * (FOLLOW_RADIUS if following else 1.0)
        return bool(keys & (LEFT | RIGHT)) and math.dist((x, y), line.ball(t)) <= reach

    for frame in frames[bisect_left(times, math.floor(line.start_ms)) :]:
        while len(out) < len(line.parts) and line.parts[len(out)] < frame.time_ms:
            t = line.parts[len(out)]
            if prev is not None:
                share = (t - prev.time_ms) / (frame.time_ms - prev.time_ms)
                x = prev.x + (frame.x - prev.x) * share
                y = prev.y + (frame.y - prev.y) * share
                following = on_ball(t, x, y, prev.keys)
            released = frame.time_ms <= math.ceil(t) and not frame.keys & (LEFT | RIGHT)
            out.append(following and not released)
        if len(out) == len(line.parts):
            return out
        following = on_ball(frame.time_ms, frame.x, frame.y, frame.keys)
        prev = frame
    return out + [following] * (len(line.parts) - len(out))  # parts after the last frame


def stable_slider_result(head_hit: bool, followed: int, parts: int) -> HitResult:
    """stable's result for a slider: the share of its head and parts that were hit."""
    hit, total = int(head_hit) + followed, 1 + parts
    if hit == total:
        return "300"
    if hit * 2 >= total:
        return "100"
    return "50" if hit > 0 else "miss"


# ---------- Spinners ----------


def spins_required(od: float, duration_ms: float) -> int:
    """Whole rotations a spinner asks for: 1.5 to 3.75 a second, by OD (lazer's rule)."""
    return int(duration_ms / 1000 * difficulty_range(od, 1.5, 2.5, 3.75))


def rotations(frames: Sequence[Frame], times: Sequence[int], start: float, end: float) -> float:
    """Whole turns of the cursor around the spinner's centre while a key is held, between
    the spinner's start and end, no faster than osu! counts (477 rpm)."""
    total = 0.0
    prev: Frame | None = None
    for frame in frames[bisect_left(times, math.floor(start)) :]:
        if frame.time_ms > end:
            break
        if prev is not None and frame.keys & (LEFT | RIGHT) and prev.keys & (LEFT | RIGHT):
            a0 = math.atan2(prev.y - SPINNER_CENTRE[1], prev.x - SPINNER_CENTRE[0])
            a1 = math.atan2(frame.y - SPINNER_CENTRE[1], frame.x - SPINNER_CENTRE[0])
            delta = (a1 - a0 + math.pi) % (2 * math.pi) - math.pi
            total += min(abs(delta), MAX_SPIN_PER_MS * max(frame.time_ms - prev.time_ms, 0))
        prev = frame
    return total / (2 * math.pi)


def spinner_result(spun: float, required: int) -> HitResult:
    """lazer's: all the rotations a 300, over 90% a 100, over 75% a 50."""
    if required <= 0 or spun >= required:
        return "300"
    progress = spun / required
    if progress > 0.9:
        return "100"
    return "50" if progress > 0.75 else "miss"


# ---------- The judge ----------


def judge(osu: OsuFile, frames: Sequence[Frame], conditions: Conditions,
          stable: bool = False) -> list[Judgement]:  # fmt: skip
    """One Judgement per hit object, in map order, by stable's rules or lazer's."""
    offset = EARLY_FORMAT_OFFSET_MS if osu.format_version < 5 else 0
    # Where each note is drawn: flipped by HR, then moved by its stack.
    shifts = [stack_offset(h, conditions.radius)
              for h in stack_heights(osu, conditions.preempt_ms)]  # fmt: skip
    notes = [(i, h) for i, h in enumerate(osu.hit_objects) if h.kind != "spinner"]
    targets = [
        _Target(
            idx=i,
            kind=h.kind,
            time_ms=h.time_ms + offset,
            x=h.x + shifts[i],
            y=(PLAYFIELD_HEIGHT - h.y if conditions.flip_y else h.y) + shifts[i],
            obj=h,
            order=order,
            end_ms=end_time_ms(h, osu.difficulty, osu.timing_points) + offset,
        )
        for order, (i, h) in enumerate(notes)
    ]
    windows = conditions.windows
    first_open = 0  # targets before this are all judged

    def miss_late_ones(now: int) -> None:
        # Anything still waiting past its 50 window is a miss.
        nonlocal first_open
        for t in targets[first_open:]:
            if t.time_ms + windows.meh >= now:
                break
            if t.judgement is None:
                t.judgement = Judgement(t.idx, t.kind, t.time_ms, "miss")
        while first_open < len(targets) and targets[first_open].judgement is not None:
            first_open += 1

    def earlier_than(target: _Target) -> list[_Target]:
        # Back from the target, as far as anything could still be going.
        out = []
        for k in range(target.order - 1, -1, -1):
            t = targets[k]
            if t.end_ms < target.time_ms - STABLE_LOCK_LOOKBACK_MS:
                break
            out.append(t)
        return out

    def blocks(t: _Target, now: int, start_ms: int) -> bool:
        done = t.judgement is not None and (t.kind != "slider" or now >= t.end_ms)
        return not done and t.end_ms + STABLE_LOCK_LENIENCY_MS < start_ms

    def press(now: int, x: float, y: float) -> None:
        # The earliest unjudged circle that has appeared and is under the cursor.
        target = None
        for t in targets[first_open:]:
            if t.time_ms - conditions.preempt_ms > now:
                break  # not on screen yet, nor anything after it
            if t.judgement is None and math.dist((x, y), (t.x, t.y)) <= conditions.radius:
                target = t
                break
        if target is None:
            return

        result = windows.result(now - target.time_ms)
        if result is None:
            return  # too early: the circle shakes, the press is used up
        if stable:
            # stable's note lock (lazer's LegacyHitPolicy): no hit while anything earlier
            # that ends before this note starts is still going (a slider until its end).
            if any(blocks(t, now, target.time_ms) for t in earlier_than(target)):
                return
            waiting = []  # nothing is missed by it: earlier notes run out on their own
        else:
            earlier = [t for t in targets[first_open:] if t.time_ms < target.time_ms]
            # Note lock, as lazer's StartTimeOrderedHitPolicy: the latest earlier circle
            # must be judged, or its time must have come. Otherwise the circle shakes.
            if earlier and earlier[-1].judgement is None and now < earlier[-1].time_ms:
                return
            waiting = [t for t in earlier if t.judgement is None]

        target.judgement = Judgement(
            target.idx,
            target.kind,
            target.time_ms,
            result,
            hit_ms=now,
            error_ms=now - target.time_ms,
            distance_px=math.dist((x, y), (target.x, target.y)),
        )
        for t in waiting:  # hitting a later circle misses the earlier ones
            t.judgement = Judgement(t.idx, t.kind, t.time_ms, "miss", forced=True)

    held = 0
    for frame in frames:
        miss_late_ones(frame.time_ms - (STABLE_LATE_MISS_MS if stable else 0))
        for button in (LEFT, RIGHT):
            down = bool(frame.keys & button)
            if down and not held & button:
                press(frame.time_ms, frame.x, frame.y)
            held = held | button if down else held & ~button

    for t in targets:  # never hit by the end of the replay
        if t.judgement is None:
            t.judgement = Judgement(t.idx, t.kind, t.time_ms, "miss")

    times = [f.time_ms for f in frames]
    judged: dict[int, Judgement] = {}
    for t in targets:
        assert t.judgement is not None
        judged[t.idx] = t.judgement
        if stable and t.kind == "slider":
            line = slider_timeline(osu, t.obj, offset, conditions.flip_y, shifts[t.idx])
            followed = sum(followed_parts(frames, times, line, conditions.radius))
            head_hit = t.judgement.result != "miss"
            result = stable_slider_result(head_hit, followed, len(line.parts))
            judged[t.idx] = replace(t.judgement, result=result)
    for i, h in enumerate(osu.hit_objects):
        if h.kind == "spinner" and h.end_time_ms is not None:
            start, end = h.time_ms + offset, h.end_time_ms + offset
            spun = rotations(frames, times, start, end)
            result = spinner_result(spun, spins_required(conditions.od, end - start))
            judged[i] = Judgement(i, "spinner", start, result)
    return [judged[i] for i in sorted(judged)]


def counts(judgements: Sequence[Judgement]) -> dict[HitResult, int]:
    """How many of each result, like the counts osu! shows for a play."""
    totals: dict[HitResult, int] = {"300": 0, "100": 0, "50": 0, "miss": 0}
    for j in judgements:
        totals[j.result] += 1
    return totals
