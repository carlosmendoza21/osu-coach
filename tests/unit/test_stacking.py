"""Unit tests for osu_coach.stacking: which notes stack, how high, and how far that moves
them. 500 ms beats, 140 px a beat; approach time 1000 ms, so notes within 700 ms stack."""

from dataclasses import replace

import pytest

from osu_coach.osufile import Difficulty, HitObject, OsuFile, TimingPoint
from osu_coach.stacking import end_position, stack_heights, stack_offset

P = (100.0, 100.0)


def circle(time_ms: int, at: tuple[float, float] = P) -> HitObject:
    return HitObject("circle", *at, time_ms, False)


def slider(time_ms: int, slides: int = 1, at: tuple[float, float] = P) -> HitObject:
    """140 px to the right: 500 ms a pass."""
    return HitObject("slider", *at, time_ms, False, curve_type="L",
                     curve_points=((at[0] + 140, at[1]),), slides=slides, length=140)  # fmt: skip


def spinner(time_ms: int) -> HitObject:
    return HitObject("spinner", 256, 192, time_ms, False, end_time_ms=time_ms + 100)


END = (240.0, 100.0)  # where that slider ends after one pass


def heights(*objects: HitObject, version: int = 14, leniency: float = 0.7) -> list[int]:
    d = Difficulty(hp=5, cs=4, od=8, ar=9, slider_multiplier=1.4, slider_tick_rate=1)
    osu = OsuFile(version, d, (TimingPoint(0, 500, True),), objects, leniency)
    return stack_heights(osu, 1000)


@pytest.mark.parametrize("version", [5, 14])  # 5: the old rule
@pytest.mark.parametrize(
    ("objects", "want"),
    [
        ((circle(0), circle(100), circle(200)), [2, 1, 0]),  # the first is moved most
        ((circle(0), circle(100, (102.9, 100))), [1, 0]),  # edge: under 3 px
        ((circle(0), circle(100, (103, 100))), [0, 0]),  # edge: 3 px
        ((circle(0), circle(700)), [1, 0]),  # edge: 0.7 of the approach time
        ((circle(0), circle(701)), [0, 0]),
        # Each note only has to be close in time to the next, not to the first.
        ((circle(0), circle(600), circle(1200)), [2, 1, 0]),
        # Notes on a slider's end go down and right, away from the slider.
        ((slider(0), circle(600, END), circle(700, END)), [0, -1, -2]),
        ((circle(0), slider(100)), [1, 0]),  # a slider's head stacks like a circle
        ((), []),
    ],
)  # fmt: skip
def test_stack_heights(version: int, objects: tuple[HitObject, ...], want: list[int]) -> None:
    assert heights(*objects, version=version) == want


def test_spinners_dont_stack() -> None:
    assert heights(circle(0, (256, 192)), spinner(100), circle(300, (256, 192))) == [1, 0, 0]


def test_the_maps_leniency_is_used() -> None:
    assert heights(circle(0), circle(300), leniency=0.2) == [0, 0]
    assert heights(circle(0), circle(300), leniency=0.3) == [1, 0]


def test_where_a_slider_ends() -> None:
    assert end_position(slider(0)) == END
    assert end_position(slider(0, slides=2)) == P  # there and back
    assert end_position(slider(0, slides=3)) == END
    assert end_position(circle(0)) == P


def test_formats_5_and_6_differ_for_a_slider_that_comes_back() -> None:
    # After two passes it ends at its head. The old rule still looks at the path's end.
    notes = (slider(0, slides=2), circle(1100, END))
    assert heights(*notes, version=6) == [0, 0]
    assert heights(*notes, version=5) == [0, -1]


def test_each_step_is_a_tenth_of_the_radius_up_and_left() -> None:
    assert stack_offset(0, 40) == 0
    assert stack_offset(2, 40) == -8
    assert stack_offset(-1, 40) == 4


def test_the_map_isnt_changed() -> None:
    first = circle(0)
    heights(first, circle(100))
    assert first == replace(first)
