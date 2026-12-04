"""Unit tests for osu_coach.slider_path: each curve type on shapes whose points are known
by geometry, then cutting or extending the path to the slider's length."""

import math

import pytest

from osu_coach.slider_path import Point, drawn_path, slider_path


def near(p: Point, want: Point, within: float = 0.3) -> bool:
    return math.dist(p, want) <= within


# ---------- Curve types ----------


@pytest.mark.parametrize(
    ("curve", "points", "length", "at", "want"),
    [
        ("L", [(0, 0), (100, 0)], 100, 25, (25, 0)),
        ("L", [(0, 0), (30, 0), (30, 40)], 70, 50, (30, 20)),  # round a corner
        ("B", [(0, 0), (100, 0)], 100, 50, (50, 0)),  # two points: a straight line
        ("B", [(0, 0), (50, 100), (100, 0)], 147.89, 73.95, (50, 50)),  # a parabola's top
        # A repeated point (a red anchor) is a sharp corner the path goes through.
        ("B", [(0, 0), (50, 0), (50, 0), (50, 50)], 100, 50, (50, 0)),
        ("B", [(0, 0), (50, 0), (50, 0), (50, 50)], 100, 75, (50, 25)),
        # Half a circle of radius 50 around (50, 0), either way round.
        ("P", [(0, 0), (50, 50), (100, 0)], 50 * math.pi, 25 * math.pi, (50, 50)),
        ("P", [(0, 0), (50, -50), (100, 0)], 50 * math.pi, 25 * math.pi, (50, -50)),
        # Three quarters of one: the long way round, through the middle point.
        ("P", [(0, 0), (100, 0), (50, -50)], 75 * math.pi, 25 * math.pi, (50, 50)),
        ("P", [(0, 0), (50, 0), (100, 0)], 100, 50, (50, 0)),  # edge: in a line, no circle
        ("P", [(0, 0), (50, 0), (50, 0), (50, 50)], 100, 50, (50, 0)),  # edge: 4 points: Bézier
        ("C", [(0, 0), (50, 0), (100, 0)], 100, 75, (75, 0)),
    ],
)
def test_where_the_ball_is(
    curve: str, points: list[Point], length: float, at: float, want: Point
) -> None:
    assert near(slider_path(curve, points, length).position_at(at), want)


def test_an_arc_stays_on_its_circle() -> None:
    path = slider_path("P", [(0, 0), (50, 50), (100, 0)], 50 * math.pi)

    assert all(math.dist(p, (50, 0)) == pytest.approx(50, abs=0.05) for p in path.points)


def test_a_catmull_curve_goes_through_every_point() -> None:
    points: list[Point] = [(0, 0), (50, 40), (100, 0), (150, 40)]
    drawn = drawn_path("C", points)

    assert all(min(math.dist(p, q) for q in drawn) < 1e-6 for p in points)


# ---------- The slider's length ----------


@pytest.mark.parametrize(
    ("length", "end"),
    [
        (100, (100, 0)),
        (60, (60, 0)),  # cut
        (130, (130, 0)),  # extended the way it was going
    ],
)
def test_the_path_is_as_long_as_the_slider(length: float, end: Point) -> None:
    path = slider_path("L", [(0, 0), (100, 0)], length)

    assert path.length == length
    assert near(path.points[-1], end, 1e-9)


def test_extending_follows_the_last_segment() -> None:
    path = slider_path("L", [(0, 0), (30, 0), (30, 40)], 80)

    assert near(path.points[-1], (30, 50), 1e-9)


def test_positions_past_the_ends_are_the_ends() -> None:
    path = slider_path("L", [(0, 0), (100, 0)], 100)

    assert path.position_at(-5) == (0, 0)
    assert path.position_at(500) == (100, 0)


@pytest.mark.parametrize(
    ("points", "length"),
    [([(5, 5)], 0), ([(5, 5)], 50), ([(5, 5), (5, 5)], 50), ([(5, 5), (9, 5)], 0)],
    ids=["one-point", "one-point-with-length", "all-the-same", "no-length"],
)
def test_a_slider_that_goes_nowhere(points: list[Point], length: float) -> None:
    # Edge: broken maps have these; the ball stays at the head.
    assert slider_path("B", points, length).position_at(10) == (5, 5)
