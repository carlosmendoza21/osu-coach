"""Unit tests for osu_coach.miss.features: what the miss model knows about each note, worked
out by hand on a small map (500 ms beats, sliders 280 px a second), and what it predicts."""

import math

import pytest

from osu_coach.difficulty import play_conditions
from osu_coach.miss.features import FEATURES, NoteFeatures, note_features, press_results, row
from osu_coach.osufile import Difficulty, HitObject, OsuFile, TimingPoint

DIFFICULTY = Difficulty(hp=5, cs=4, od=8, ar=9, slider_multiplier=1.4, slider_tick_rate=1)


def circle(time_ms: int, x: float = 100, y: float = 100) -> HitObject:
    return HitObject("circle", x, y, time_ms, False)


OBJECTS = (
    circle(1000),
    # From x 200 to 340, over 500 ms: ends at 2000.
    HitObject("slider", 200, 100, 1500, False, "L", ((340.0, 100.0),), 1, 140),
    circle(2250, 340, 200),
    HitObject("spinner", 256, 192, 3000, False, end_time_ms=4000),
    circle(4500),
    circle(4600, 130, 100),
    circle(4700, 130, 140),
)


def features(*mods: str, objects: tuple[HitObject, ...] = OBJECTS) -> dict[int, NoteFeatures]:
    osu = OsuFile(14, DIFFICULTY, (TimingPoint(0, 500, True),), objects)
    return note_features(osu, play_conditions(DIFFICULTY, mods))


D = 2 * play_conditions(DIFFICULTY, ()).radius  # a circle's diameter: about 73 px


def test_every_circle_and_slider_head_has_features() -> None:
    assert list(features()) == [0, 1, 2, 4, 5, 6]  # not the spinner; places in the map kept
    assert features(objects=()) == {}


def test_a_note_after_a_slider_is_measured_from_the_sliders_end() -> None:
    f = features()[2]

    assert f.travel == pytest.approx(100 / D)  # from (340, 100); its head is 172 px away
    assert (f.free_ms, f.gap_ms) == (250, 750)
    assert f.speed == pytest.approx(100 / D / 0.25)  # a second
    assert (f.slider, f.after_slider) == (0, 1)
    assert f.beat_fraction == 1.5


def test_a_slider_head_and_what_comes_after_it() -> None:
    f = features()[1]

    assert (f.slider, f.after_slider, f.free_ms) == (1, 0, 500)
    assert f.next_gap_ms == 750  # to the next note's time, from its head
    assert f.next_travel == pytest.approx(100 / D)  # from its end


def test_what_isnt_there_is_nan() -> None:
    first, before_spinner, after_spinner, last = (features()[i] for i in (0, 2, 4, 6))

    assert all(math.isnan(v) for v in (first.travel, first.free_ms, first.gap_ms, first.speed,
                                       first.angle, first.beat_fraction))  # fmt: skip
    # A spinner leaves the cursor anywhere: the time counts, the distance means nothing.
    assert math.isnan(before_spinner.next_travel) and before_spinner.next_gap_ms == 750
    assert math.isnan(after_spinner.travel) and after_spinner.free_ms == 500
    assert math.isnan(last.next_gap_ms) and math.isnan(last.next_travel)


def test_quick_notes_in_a_row() -> None:
    # 100 ms apart, under a quarter of a beat (125): the third quick note is 2 into a run.
    assert [f.run for f in features().values()] == [0, 0, 0, 0, 1, 2]
    # A slower note ends the run; the next quick one starts another.
    more = features(objects=(*OBJECTS, circle(5200), circle(5300)))
    assert [f.run for f in more.values()][-3:] == [2, 0, 1]


def test_the_angle_and_the_place_in_the_map() -> None:
    f = features()

    assert f[6].angle == pytest.approx(90)  # right, then down
    assert [round(f[i].progress, 3) for i in (0, 2, 6)] == [0, round(1250 / 3700, 3), 1]


def test_one_note_is_at_the_start() -> None:
    assert features(objects=(circle(1000),))[0].progress == 0  # edge: a map of no length


def test_times_are_real_with_dt() -> None:
    plain, dt = features()[2], features("DT")[2]

    for name in ("free_ms", "gap_ms", "next_gap_ms", "approach_ms", "window_ms"):
        assert getattr(dt, name) == pytest.approx(getattr(plain, name) / 1.5), name
    for name in ("speed", "bpm"):
        assert getattr(dt, name) == pytest.approx(getattr(plain, name) * 1.5), name
    for name in ("travel", "beat_fraction", "progress", "run", "angle"):
        assert getattr(dt, name) == pytest.approx(getattr(plain, name), nan_ok=True), name


def test_the_maps_difficulty() -> None:
    f = features()[0]

    # OD 8: a 300 within 31.5 ms; AR 9: on screen for 600 ms.
    assert (f.bpm, f.approach_ms, f.window_ms) == (120, 600, 31.5)
    assert f.radius_px == D / 2
    assert features("HR")[0].radius_px < f.radius_px


def test_a_note_before_the_last_slider_ended() -> None:
    # Edge: no time to get there; the speed is worked out over 20 ms, not 0 or less.
    f = features(objects=(*OBJECTS[:2], circle(1900, 340, 173)))[2]

    assert f.free_ms == -100
    assert f.speed == pytest.approx(73 / D / 0.02)


def test_a_row_has_every_feature_in_order() -> None:
    f = features()[2]

    assert list(row(f)) == pytest.approx([getattr(f, name) for name in FEATURES], nan_ok=True)
    assert len(FEATURES) == 16


# OD 8: a 300 within 31.5 ms, a 50 within 119.5.
@pytest.mark.parametrize(
    ("error_ms", "missed", "off"),
    [
        (0, False, False),
        (31, False, False),
        (-31, False, False),
        (32, False, True),  # edge: just outside
        (-119, False, True),
        (120, True, True),  # edge
        (-300, True, True),  # pressed far too early: used up as a miss
        (None, True, True),  # never pressed
    ],
)
def test_press_results(error_ms: int | None, missed: bool, off: bool) -> None:
    assert press_results(error_ms, play_conditions(DIFFICULTY, ())) == (missed, off)
