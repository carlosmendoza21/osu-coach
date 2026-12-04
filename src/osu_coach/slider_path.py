"""Where a slider's ball is: the slider's path as a line of points, and the point at any
distance along it.

A .osu slider gives its curve type and control points (the head first, at the object's
x and y), and its length in osu! pixels. The path follows osu!'s four curve types, as
lazer's SliderPath and PathApproximator build them:
- L (linear): straight lines between the points.
- P (perfect circle): the arc through exactly three points. Any other number of points,
  or three in a line, is drawn as a Bézier instead.
- B (Bézier): one curve per segment, segments split where a point repeats (the editor's
  red anchors). Two points make a straight line.
- C (Catmull-Rom): old maps only; a smooth curve through every point.
The drawn path is then cut to the slider's length, or, if it's shorter, its last segment
is extended in the same direction until it's long enough.
"""

import itertools
import math
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass

Point = tuple[float, float]

BEZIER_STEP_PX = 2.0  # roughly one sample per 2 px of control polygon: under 0.25 px off
ARC_STEP_PX = 2.0
CATMULL_DETAIL = 50  # points per Catmull-Rom segment, as lazer


def _linear(points: Sequence[Point]) -> list[Point]:
    return list(points)


def _bezier_segment(points: Sequence[Point]) -> list[Point]:
    """One Bézier curve, sampled finely (de Casteljau)."""
    if len(points) <= 2:
        return list(points)
    polygon = sum(math.dist(a, b) for a, b in itertools.pairwise(points))
    steps = max(2, math.ceil(polygon / BEZIER_STEP_PX))
    out = []
    for s in range(steps + 1):
        t = s / steps
        work = list(points)
        while len(work) > 1:
            work = [((1 - t) * a[0] + t * b[0], (1 - t) * a[1] + t * b[1])
                    for a, b in itertools.pairwise(work)]  # fmt: skip
        out.append(work[0])
    return out


def _bezier(points: Sequence[Point]) -> list[Point]:
    """Bézier segments, split where a point repeats (a red anchor ends one, starts the next)."""
    segments: list[list[Point]] = [[points[0]]]
    for p in points[1:]:
        if p == segments[-1][-1]:
            segments.append([p])  # a repeated point: this segment ends, the next starts
        else:
            segments[-1].append(p)
    out: list[Point] = [points[0]]
    for segment in segments:
        if len(segment) >= 2:
            out.extend(_bezier_segment(segment)[1:])  # its first point ends the last one
    return out


def _circle(points: Sequence[Point]) -> list[Point] | None:
    """The arc from the first point through the second to the third; None if they're in a
    line (no circle passes through them)."""
    (ax, ay), (bx, by), (cx, cy) = points
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-3:
        return None
    a2, b2, c2 = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    ox = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    oy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    radius = math.dist((ox, oy), (ax, ay))
    start = math.atan2(ay - oy, ax - ox)
    end = math.atan2(cy - oy, cx - ox)
    # Which way round: the side of the line a->c the middle point is on.
    clockwise = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) < 0
    sweep = end - start
    if clockwise:
        while sweep > 0:
            sweep -= 2 * math.pi
    else:
        while sweep < 0:
            sweep += 2 * math.pi
    steps = max(2, math.ceil(abs(sweep) * radius / ARC_STEP_PX))
    angles = (start + sweep * s / steps for s in range(steps + 1))
    return [(ox + radius * math.cos(a), oy + radius * math.sin(a)) for a in angles]


def _catmull(points: Sequence[Point]) -> list[Point]:
    out: list[Point] = []
    n = len(points)
    for i in range(n - 1):
        v1 = points[i - 1] if i > 0 else points[i]
        v2 = points[i]
        v3 = points[i + 1]
        v4 = points[i + 2] if i < n - 2 else (2 * v3[0] - v2[0], 2 * v3[1] - v2[1])
        for c in range(CATMULL_DETAIL):
            t = c / CATMULL_DETAIL
            t2, t3 = t * t, t * t * t
            out.append(tuple(  # type: ignore[arg-type]
                0.5 * (2 * v2[k] + (-v1[k] + v3[k]) * t
                       + (2 * v1[k] - 5 * v2[k] + 4 * v3[k] - v4[k]) * t2
                       + (-v1[k] + 3 * v2[k] - 3 * v3[k] + v4[k]) * t3)
                for k in (0, 1)))  # fmt: skip
    out.append(points[-1])
    return out


def drawn_path(curve_type: str, points: Sequence[Point]) -> list[Point]:
    """The curve through the control points (the head first), before cutting to length."""
    if len(points) < 2:
        return list(points)
    if curve_type == "L":
        return _linear(points)
    if curve_type == "P" and len(points) == 3:
        arc = _circle(points)
        if arc is not None:
            return arc
    if curve_type == "C":
        return _catmull(points)
    return _bezier(points)  # B, and P that isn't a circle


@dataclass(frozen=True)
class SliderPath:
    """A slider's path as points, with the distance along it at each one."""

    points: tuple[Point, ...]
    distances: tuple[float, ...]  # from the head, one per point; the last is the length

    @property
    def length(self) -> float:
        return self.distances[-1]

    def position_at(self, distance: float) -> Point:
        """The point `distance` px along the path (clamped to its ends)."""
        if distance <= 0 or len(self.points) == 1:
            return self.points[0]
        if distance >= self.length:
            return self.points[-1]
        i = bisect_left(self.distances, distance)
        d0, d1 = self.distances[i - 1], self.distances[i]
        (x0, y0), (x1, y1) = self.points[i - 1], self.points[i]
        t = (distance - d0) / (d1 - d0) if d1 > d0 else 0.0
        return (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)


def slider_path(curve_type: str, points: Sequence[Point], length: float) -> SliderPath:
    """The path a slider's ball follows, exactly `length` px long (if it has any length)."""
    drawn = drawn_path(curve_type, points)
    # Repeated points add nothing and would divide by zero below.
    path = [drawn[0]] + [p for a, p in itertools.pairwise(drawn) if p != a]
    distances = [0.0]
    for a, b in itertools.pairwise(path):
        distances.append(distances[-1] + math.dist(a, b))

    if distances[-1] > length:  # cut at the length
        i = bisect_left(distances, length)
        end = SliderPath(tuple(path), tuple(distances)).position_at(length)
        path, distances = [*path[:i], end], [*distances[:i], length]
    elif distances[-1] < length and len(path) >= 2:  # extend the last segment
        (x0, y0), (x1, y1) = path[-2], path[-1]
        seg = math.dist(path[-2], path[-1])
        extra = length - distances[-1]
        path[-1] = (x1 + (x1 - x0) / seg * extra, y1 + (y1 - y0) / seg * extra)
        distances[-1] = length
    return SliderPath(tuple(path), tuple(distances))
