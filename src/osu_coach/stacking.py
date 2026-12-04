"""Stacking: notes at (almost) the same spot, close in time, are drawn a little up and to
the left of each other so each can be seen. The player aims at where they're drawn, so
the judge must too.

As lazer's OsuBeatmapProcessor (which copies stable): notes within 3 px of each other,
the later starting within approach time x StackLeniency of the earlier one's end, stack.
Each level of a stack moves a note by a tenth of the circle radius, up and left. Format v6
and later work backwards from the end of the map; older formats use stable's first rule,
forwards.
"""

import math
from collections.abc import Sequence
from dataclasses import replace

from osu_coach.osufile import HitObject, OsuFile
from osu_coach.patterns import end_time_ms
from osu_coach.slider_path import slider_path

STACK_DISTANCE = 3.0  # px: closer than this is "the same spot"
Point = tuple[float, float]


def end_position(obj: HitObject) -> Point:
    """Where an object ends: a slider's path end after an odd number of passes, its head
    after an even number; anything else, where it is."""
    if obj.kind != "slider" or obj.slides % 2 == 0:
        return (obj.x, obj.y)
    path = slider_path(obj.curve_type or "B", ((obj.x, obj.y), *obj.curve_points), obj.length)
    return path.points[-1]


def stack_heights(osu: OsuFile, preempt_ms: float) -> list[int]:
    """Each object's stack height: how many steps up and left it's drawn (can be
    negative: notes after a slider's end stack down and right of it)."""
    objs = osu.hit_objects
    starts = [o.time_ms for o in objs]
    ends = [end_time_ms(o, osu.difficulty, osu.timing_points) for o in objs]
    pos: list[Point] = [(o.x, o.y) for o in objs]
    end_pos = [end_position(o) for o in objs]
    threshold = preempt_ms * osu.stack_leniency
    if osu.format_version < 6:
        # The old rule uses the path's own end, however many passes the slider makes.
        path_end = [end_position(o) if o.slides % 2 else end_position(_one_pass(o)) for o in objs]
        return _old(objs, starts, ends, pos, path_end, threshold)
    return _new(objs, starts, ends, pos, end_pos, threshold)


def _one_pass(obj: HitObject) -> HitObject:
    return replace(obj, slides=1)


def _close(a: Point, b: Point) -> bool:
    return math.dist(a, b) < STACK_DISTANCE


def _new(objs: Sequence[HitObject], starts: list[int], ends: list[int], pos: list[Point],
         end_pos: list[Point], threshold: float) -> list[int]:  # fmt: skip
    height = [0] * len(objs)
    for i in range(len(objs) - 1, 0, -1):
        if height[i] != 0 or objs[i].kind == "spinner":
            continue
        cur = i
        n = i
        if objs[i].kind == "circle":
            while n > 0:
                n -= 1
                if objs[n].kind == "spinner":
                    continue
                if starts[cur] - ends[n] > threshold:
                    break  # too long ago to stack
                if objs[n].kind == "slider" and _close(end_pos[n], pos[cur]):
                    # Notes on a slider's end stack away from it, down and right.
                    offset = height[cur] - height[n] + 1
                    for j in range(n + 1, i + 1):
                        if _close(end_pos[n], pos[j]):
                            height[j] -= offset
                    break
                if _close(pos[n], pos[cur]):
                    height[n] = height[cur] + 1
                    cur = n
        elif objs[i].kind == "slider":
            while n > 0:
                n -= 1
                if objs[n].kind == "spinner":
                    continue
                if starts[cur] - starts[n] > threshold:
                    break
                if _close(end_pos[n], pos[cur]):
                    height[n] = height[cur] + 1
                    cur = n
    return height


def _old(objs: Sequence[HitObject], starts: list[int], ends: list[int], pos: list[Point],
         path_end: list[Point], threshold: float) -> list[int]:  # fmt: skip
    # As lazer's applyStackingOld, which keeps from the next note its start time.
    height = [0] * len(objs)
    for i in range(len(objs)):
        if height[i] != 0 and objs[i].kind != "slider":
            continue
        start_time: float = ends[i]
        slider_stack = 0
        for j in range(i + 1, len(objs)):
            if starts[j] - threshold > start_time:
                break
            if _close(pos[j], pos[i]):
                height[i] += 1
                start_time = starts[j]
            elif objs[i].kind == "slider" and _close(pos[j], path_end[i]):
                slider_stack += 1
                height[j] -= slider_stack
                start_time = starts[j]
    return height


def stack_offset(height: int, radius: float) -> float:
    """How far a stacked note moves, in x and in y (up and left for a positive height)."""
    return -height * radius / 10
