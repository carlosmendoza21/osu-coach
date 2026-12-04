"""Unit tests for osu_coach.judge.

Small maps and presses are built by hand, so each rule can be checked alone. The map is
OD 10 (300 within 19.5 ms, 100 within 59.5, 50 within 99.5), CS 4 (radius about 36.5 px)
and AR 10 (objects appear 450 ms early). Judged by lazer's rules unless a test says stable.
Real replays checked against their official counts are in
tests/integration/test_judge_live.py.
"""

import math
from collections.abc import Sequence
from dataclasses import replace

import pytest

from osu_coach.difficulty import play_conditions
from osu_coach.judge import (
    EARLY_FORMAT_OFFSET_MS,
    Judgement,
    counts,
    followed_parts,
    judge,
    rotations,
    slider_timeline,
    spinner_result,
    spins_required,
    stable_slider_result,
)
from osu_coach.osrfile import Frame
from osu_coach.osufile import Difficulty, HitKind, HitObject, OsuFile, TimingPoint

M1, M2, K1, K2, SMOKE = 1, 2, 5, 10, 16  # as replays store keys (K1 also sets M1's bit)
P, Q = (100.0, 100.0), (400.0, 300.0)  # two places far apart


def obj(time_ms: int, at: tuple[float, float] = P, kind: HitKind = "circle") -> HitObject:
    return HitObject(kind=kind, x=at[0], y=at[1], time_ms=time_ms, new_combo=False)


def osu_file(*objects: HitObject, version: int = 14) -> OsuFile:
    diff = Difficulty(hp=5, cs=4, od=10, ar=10, slider_multiplier=1.4, slider_tick_rate=1)
    # Every real map has a timing point; stacking needs one to know when sliders end.
    return OsuFile(version, diff, (TimingPoint(0, 500, True),), tuple(objects))


def tap(time_ms: int, at: tuple[float, float] = P, key: int = M1) -> list[Frame]:
    """A key going down at `time_ms` and up 20 ms later, with the cursor at `at`."""
    return [Frame(time_ms, *at, key), Frame(time_ms + 20, *at, 0)]


def run(
    osu: OsuFile, *taps: list[Frame], mods: Sequence[str] = (), end: int = 100_000,
    stable: bool = False,
) -> list[Judgement]:  # fmt: skip
    frames = sorted((f for t in taps for f in t), key=lambda f: f.time_ms)
    frames.append(Frame(end, 0, 0, 0))  # the replay runs on past the last object
    return judge(osu, frames, play_conditions(osu.difficulty, list(mods)), stable=stable)


def results(judgements: Sequence[Judgement]) -> list[str]:
    return [j.result for j in judgements]


# ---------- Timing ----------


@pytest.mark.parametrize(
    ("press_ms", "result"),
    [
        (1000, "300"),
        (1019, "300"),  # inside 19.5 ms
        (981, "300"),
        (1020, "100"),  # just outside
        (940, "50"),  # 60 ms early
        (1099, "50"),
        (900, "miss"),  # 100 ms early: inside 400 ms, so the press is used up as a miss
        (600, "miss"),
    ],
)
def test_timing(press_ms: int, result: str) -> None:
    [j] = run(osu_file(obj(1000)), tap(press_ms))

    assert j.result == result
    assert (j.hit_ms, j.error_ms, j.distance_px) == (press_ms, press_ms - 1000, 0)
    assert not j.forced


def test_a_press_too_early_is_ignored() -> None:
    # 401 ms early doesn't count at all; the on-time press after it still hits.
    [j] = run(osu_file(obj(1000)), tap(599), tap(1005))

    assert (j.result, j.error_ms) == ("300", 5)


def test_a_circle_never_pressed_is_a_miss() -> None:
    [j] = run(osu_file(obj(1000)))

    assert j == Judgement(0, "circle", 1000, "miss")  # no press, no error, not forced


def test_a_press_too_late_finds_the_circle_missed() -> None:
    # 100 ms late: the 50 window (99.5 ms) has passed, so the circle was already missed.
    [j] = run(osu_file(obj(1000)), tap(1100))

    assert (j.result, j.hit_ms) == ("miss", None)


def test_the_replay_ending_early_misses_the_rest() -> None:
    js = run(osu_file(obj(1000), obj(5000)), tap(1000), end=2000)

    assert results(js) == ["300", "miss"]


# ---------- Aim ----------


@pytest.mark.parametrize(
    ("offset", "hit"),
    [
        (0, True),
        (30, True),
        (36.4, True),  # the radius is 36.48 x 1.00041 = 36.495
        (36.6, False),  # just outside
        (80, False),
    ],
)
def test_the_cursor_must_be_on_the_circle(offset: float, hit: bool) -> None:
    [j] = run(osu_file(obj(1000)), tap(1000, (P[0] + offset, P[1])))

    assert j.result == ("300" if hit else "miss")
    if hit:
        assert j.distance_px == pytest.approx(offset)


def test_aim_error_is_the_distance_from_the_center() -> None:
    [j] = run(osu_file(obj(1000)), tap(1000, (P[0] + 12, P[1] + 16)))

    assert j.distance_px == pytest.approx(20)  # a 3-4-5 triangle


@pytest.mark.parametrize(
    ("mods", "cursor_y", "result"),
    [
        (("HR",), 384 - 100, "300"),  # HR flips the map: the circle is drawn at y 284
        (("HR",), 100, "miss"),  # where the file says, but not where the player saw it
        ((), 100, "300"),
    ],
)
def test_hr_flips_the_map(mods: tuple[str, ...], cursor_y: float, result: str) -> None:
    [j] = run(osu_file(obj(1000, (100, 100))), tap(1000, (100, cursor_y)), mods=mods)

    assert j.result == result


def test_hr_shrinks_the_circle() -> None:
    # CS 4 -> 5.2 with HR: the radius drops from 36.5 to 31.1 px.
    without = run(osu_file(obj(1000)), tap(1000, (P[0] + 34, P[1])))
    with_hr = run(osu_file(obj(1000)), tap(1000, (P[0] + 34, 384 - P[1])), mods=["HR"])

    assert (without[0].result, with_hr[0].result) == ("300", "miss")


# ---------- Keys ----------


def test_both_buttons_count_as_presses() -> None:
    js = run(osu_file(obj(1000), obj(1100)), tap(1000, key=M1), tap(1100, key=M2))

    assert results(js) == ["300", "300"]


def test_holding_a_key_is_one_press() -> None:
    held = [Frame(1000, *P, M1), Frame(1100, *P, M1), Frame(1150, *P, 0)]

    assert results(run(osu_file(obj(1000), obj(1100)), held)) == ["300", "miss"]


def test_a_keyboard_key_while_its_mouse_button_is_held_isnt_a_new_press() -> None:
    # M1 then K1 (which sets M1's bit too): both are "left", already down.
    frames = [Frame(1000, *P, M1), Frame(1100, *P, K1), Frame(1150, *P, 0)]

    assert results(run(osu_file(obj(1000), obj(1100)), frames)) == ["300", "miss"]


def test_the_other_button_while_one_is_held_is_a_press() -> None:
    frames = [Frame(1000, *P, M1), Frame(1100, *P, M1 | M2), Frame(1150, *P, 0)]

    assert results(run(osu_file(obj(1000), obj(1100)), frames)) == ["300", "300"]


def test_both_buttons_in_one_frame_are_two_presses() -> None:
    # Two circles at the same time and place: one press each.
    frames = [Frame(1000, *P, K1 | K2), Frame(1050, *P, 0)]

    assert results(run(osu_file(obj(1000), obj(1000)), frames)) == ["300", "300"]


def test_smoke_isnt_a_press() -> None:
    assert results(run(osu_file(obj(1000)), tap(1000, key=SMOKE))) == ["miss"]


def test_a_press_with_nothing_under_the_cursor_does_nothing() -> None:
    js = run(osu_file(obj(1000), obj(2000)), tap(1000, Q), tap(2000))

    assert results(js) == ["miss", "300"]
    assert not js[0].forced  # missed by time, not by note lock


# ---------- Which circle a press goes to ----------


def test_stacked_circles_are_hit_in_order() -> None:
    # Same place: each press goes to the earliest circle not yet judged.
    js = run(osu_file(obj(1000), obj(1100), obj(1200)), tap(1000), tap(1100), tap(1200))

    assert results(js) == ["300", "300", "300"]
    assert [j.error_ms for j in js] == [0, 0, 0]


def test_a_press_goes_to_the_earliest_circle_under_the_cursor() -> None:
    # Pressing at the second circle's time hits the first: it's earlier and also there.
    # (The other button for the second press: the first is still held at 1090.)
    js = run(osu_file(obj(1000), obj(1080)), tap(1080), tap(1090, key=M2))

    assert [(j.result, j.error_ms) for j in js] == [("50", 80), ("300", 10)]


def test_a_circle_not_on_screen_yet_cant_be_hit() -> None:
    # The second circle appears at 9550 (450 ms early); a press there before does nothing.
    js = run(osu_file(obj(1000), obj(10_000, Q)), tap(1000), tap(9_500, Q), tap(10_000, Q))

    assert results(js) == ["300", "300"]
    assert js[1].error_ms == 0


# ---------- Note lock ----------


def test_note_lock_shakes_a_later_circle() -> None:
    # Q is hit at 1050, before P's time (1100) has come and while P is waiting: it shakes.
    # The press at Q again at 1150 counts (P's time has passed) and misses P.
    js = run(osu_file(obj(1100, P), obj(1160, Q)), tap(1050, Q), tap(1150, Q))

    assert [(j.result, j.forced) for j in js] == [("miss", True), ("300", False)]
    assert js[1].error_ms == -10


def test_once_its_time_has_come_a_later_circle_can_be_hit() -> None:
    # Exactly at P's time (lazer allows simultaneous circles): Q is hit early, P missed.
    js = run(osu_file(obj(1000, P), obj(1050, Q)), tap(1000, Q))

    assert [(j.result, j.forced) for j in js] == [("miss", True), ("100", False)]  # 50 early


def test_hitting_a_later_circle_misses_every_earlier_one_waiting() -> None:
    js = run(osu_file(obj(1000, P), obj(1030, P), obj(1080, Q)), tap(1060, Q))

    assert results(js) == ["miss", "miss", "100"]
    assert [j.forced for j in js] == [True, True, False]


def test_a_judged_earlier_circle_doesnt_lock() -> None:
    js = run(osu_file(obj(1000, P), obj(1100, Q)), tap(1000, P), tap(1060, Q))

    # P is judged, so Q's early press counts at once (40 ms early: a 100).
    assert [(j.result, j.forced) for j in js] == [("300", False), ("100", False)]


# ---------- The map ----------


def test_slider_heads_are_judged_like_circles() -> None:
    js = run(osu_file(obj(1000, kind="slider"), obj(2000)), tap(1030), tap(2000))

    assert [(j.kind, j.result) for j in js] == [("slider", "100"), ("circle", "300")]


@pytest.mark.parametrize(("version", "offset"), [(4, EARLY_FORMAT_OFFSET_MS), (5, 0), (14, 0)])
def test_old_file_formats_play_24_ms_later(version: int, offset: int) -> None:
    [j] = run(osu_file(obj(1000), version=version), tap(1024))

    assert j.time_ms == 1000 + offset
    assert j.error_ms == 24 - offset


def test_no_objects() -> None:
    assert run(osu_file(), tap(1000)) == []


# ---------- counts ----------


def test_counts() -> None:
    js = run(osu_file(obj(1000), obj(2000), obj(3000), obj(4000), obj(5000)),
             tap(1000), tap(2030), tap(3070), tap(4000))  # fmt: skip

    assert counts(js) == {"300": 2, "100": 1, "50": 1, "miss": 1}
    assert counts([]) == {"300": 0, "100": 0, "50": 0, "miss": 0}


# ---------- Stacking ----------


@pytest.mark.parametrize("stable", [False, True], ids=["lazer", "stable"])
def test_a_stacked_note_is_hit_where_its_drawn(stable: bool) -> None:
    # The first of two is drawn a tenth of the radius (3.65 px) up and left. 34 px from P
    # towards the lower right is on the circle unmoved, but 39 px from where it's drawn.
    osu = osu_file(obj(1000), obj(1300))  # within 0.7 of the 450 ms approach
    d = 34 / math.sqrt(2)

    [first, _] = run(osu, tap(1000, (P[0] + d, P[1] + d)), stable=stable)
    assert first.result == "miss"
    [first, _] = run(osu, tap(1000, (P[0] - d, P[1] - d)), stable=stable)
    assert first.distance_px == pytest.approx(34 - 3.65 * math.sqrt(2), abs=0.01)


# ---------- Sliders: where the ball is and what must be followed ----------

# The test map: 140 px a beat, 500 ms beats, so 0.28 px a ms; a tick each 140 px.


def slider(length: float = 280, slides: int = 1, time_ms: int = 1000) -> HitObject:
    """A straight slider to the right from P. 280 px: 1000 ms, one tick halfway."""
    end = (P[0] + length, P[1])
    return HitObject("slider", *P, time_ms, False, "L", (end,), slides, length)


@pytest.mark.parametrize(
    ("s", "parts"),
    [
        (slider(280), [1500, 1964]),  # a tick, and the end 36 ms early
        (slider(140), [1464]),  # no tick on the end itself
        (slider(142.7), [1000 + 142.7 / 0.28 - 36]),  # edge: a tick under 10 ms from the end
        (slider(143), [1500, 1000 + 143 / 0.28 - 36]),  # edge: just over 10 ms
        (slider(140, slides=2), [1500, 1964]),  # a repeat
        (slider(210, slides=2), [1500, 1750, 2000, 2464]),  # back: the same tick, mirrored
        (slider(14), [1025]),  # edge: 50 ms long: never before its middle
    ],
    ids=["tick", "no-tick", "too-near-end", "near-end", "repeat", "mirrored", "short"],
)
def test_a_sliders_parts(s: HitObject, parts: list[float]) -> None:
    assert slider_timeline(osu_file(s), s).parts == pytest.approx(parts)


@pytest.mark.parametrize(
    ("version", "ticks"), [(7, [1250, 1500, 1750]), (8, [1500])], ids=["v7", "v8"]
)
def test_before_format_8_slider_speed_doesnt_space_out_the_ticks(
    version: int, ticks: list[float]
) -> None:
    # Twice the speed (an inherited point of -50): 560 px take 1000 ms.
    s = slider(560)
    points = (TimingPoint(0, 500, True), TimingPoint(0, -50, False))
    osu = replace(osu_file(s, version=version), timing_points=points)

    assert slider_timeline(osu, s).parts == pytest.approx([*ticks, 1964])


@pytest.mark.parametrize(
    ("time_ms", "x"),
    [(900, 100), (1000, 100), (1250, 170), (1500, 240), (1750, 170), (2000, 100), (2500, 100)],
)
def test_the_ball_goes_there_and_back(time_ms: int, x: float) -> None:
    line = slider_timeline(osu_file(slider(140, 2)), slider(140, 2))

    assert line.ball(time_ms) == pytest.approx((x, 100))


def test_hr_flips_the_ball_then_its_stack_moves_it() -> None:
    line = slider_timeline(osu_file(slider()), slider(), offset=24, flip_y=True, shift=-4)

    assert line.start_ms == 1024
    assert line.ball(1024) == pytest.approx((96, 384 - 100 - 4))


# ---------- stable's sliders ----------


def follow(start: int, end: int, off: float = 0.0, key: int = M1) -> list[Frame]:
    """Holding a key on the 280 px slider's ball, `off` px below it, letting go at `end`."""
    frames = [Frame(t, P[0] + 0.28 * max(t - 1000, 0), P[1] + off, key)
              for t in range(start, end, 10)]  # fmt: skip
    return [*frames, Frame(end, P[0] + 0.28 * max(end - 1000, 0), P[1] + off, 0)]


@pytest.mark.parametrize(
    ("frames", "result"),
    [
        (follow(1000, 2000), "300"),  # the head, the tick and the end
        (follow(1000, 1970), "300"),  # edge: let go after the early end check
        (follow(1000, 1960), "100"),  # edge: before it: 2 of 3
        (follow(1000, 1400), "50"),  # only the head: 1 of 3
        (follow(1200, 2000), "100"),  # the head never hit, the rest followed
        (follow(1600, 2000), "50"),  # only the end
        ([], "miss"),
        (follow(1090, 2000), "300"),  # the head 90 ms late: its timing isn't judged
        (follow(1000, 2000, key=SMOKE), "miss"),  # smoke isn't holding
    ],
)  # fmt: skip
def test_stable_judges_how_much_was_followed(frames: list[Frame], result: str) -> None:
    [j] = run(osu_file(slider()), frames, stable=True)

    assert (j.kind, j.result) == ("slider", result)


def test_lazer_judges_the_head_alone() -> None:
    osu = osu_file(slider())

    assert results(run(osu, tap(1000))) == ["300"]  # not followed at all
    assert results(run(osu, follow(1090, 2000))) == ["50"]


def test_a_stable_slider_keeps_its_heads_timing() -> None:
    # UR counts slider heads, whatever the slider's own result.
    [j] = run(osu_file(slider()), follow(1030, 2000), stable=True)
    assert (j.hit_ms, j.error_ms) == (1030, 30)

    [j] = run(osu_file(slider()), follow(1200, 2000), stable=True)
    assert (j.hit_ms, j.error_ms) == (None, None)


RADIUS = 36.495


@pytest.mark.parametrize(
    ("near_first", "off", "followed"),
    [
        (True, 2.39 * RADIUS, 2),  # once following, 2.4 radii is close enough
        (True, 2.41 * RADIUS, 0),
        (False, 0.99 * RADIUS, 2),
        (False, 1.01 * RADIUS, 0),  # to start, the cursor must be on the ball
    ],
)
def test_the_follow_circle(near_first: bool, off: float, followed: int) -> None:
    frames = follow(1000, 2000, off)
    if near_first:
        frames[0] = Frame(1000, *P, M1)
    line = slider_timeline(osu_file(slider()), slider())

    assert sum(followed_parts(frames, [f.time_ms for f in frames], line, RADIUS)) == followed


def end_followed(*frames: Frame) -> bool:
    """Whether a slider's only part, its end check, was followed. It's due at 1464.29, so
    osu! checks it at 1465."""
    s = slider(140.08)
    line = slider_timeline(osu_file(s), s)
    assert line.parts == pytest.approx([1464.29], abs=0.01)
    return followed_parts(frames, [f.time_ms for f in frames], line, RADIUS) == [True]


def on_ball(time_ms: int, key: int = M1, off: float = 0.0) -> Frame:
    return Frame(time_ms, P[0] + 0.28 * (time_ms - 1000), P[1] + off, key)


@pytest.mark.parametrize(
    ("change_ms", "released", "pressed"),
    [
        (1464, False, True),  # changed before the check
        (1465, False, False),  # edge: in the ms osu! checks it: needs the key before and then
        (1466, True, False),  # after it
    ],
)
def test_the_key_is_held_before_and_at_the_check(
    change_ms: int, released: bool, pressed: bool
) -> None:
    # Both from real replays: a key let go 0.4 ms after the check's time wasn't following,
    # nor was one pressed 0.8 ms after it.
    last = on_ball(1480)
    assert end_followed(on_ball(1000), on_ball(1450), on_ball(change_ms, 0)) is released
    assert end_followed(on_ball(1000, 0), on_ball(1450, 0), on_ball(change_ms), last) is pressed


@pytest.mark.parametrize(
    ("before", "after", "followed"),
    [
        (2.0, 2.7, True),  # 2.33 radii away at the check, between the two frames
        (2.1, 2.8, False),  # 2.43: gone by then, though the frame before was near enough
    ],
)
def test_the_cursor_moves_between_frames(before: float, after: float, followed: bool) -> None:
    # The check (1464.29) is 48% of the way from the frame at 1456 to the one at 1473.
    frames = (on_ball(1000), on_ball(1456, M1, before * RADIUS), on_ball(1473, M1, after * RADIUS))

    assert end_followed(*frames) is followed


@pytest.mark.parametrize(
    ("head", "followed", "parts", "result"),
    [
        (True, 3, 3, "300"),
        (True, 1, 3, "100"),  # edge: exactly half
        (True, 1, 4, "50"),  # edge: 2 of 5
        (False, 3, 3, "100"),
        (False, 1, 3, "50"),
        (False, 0, 3, "miss"),
        (True, 0, 1, "100"),
    ],
)
def test_stable_slider_result(head: bool, followed: int, parts: int, result: str) -> None:
    assert stable_slider_result(head, followed, parts) == result


# ---------- stable's note lock ----------


def test_stable_locks_until_the_earlier_note_is_judged() -> None:
    # P's time has come and gone, but it's still waiting: lazer hits Q and misses P,
    # stable shakes. Once P has run out (1099.5), Q can be hit.
    osu = osu_file(obj(1000, P), obj(1050, Q))

    assert results(run(osu, tap(1010, Q))) == ["miss", "100"]
    assert results(run(osu, tap(1010, Q), stable=True)) == ["miss", "miss"]
    js = run(osu, tap(1010, Q), tap(1105, Q), stable=True)
    assert [(j.result, j.forced) for j in js] == [("miss", False), ("100", False)]


@pytest.mark.parametrize(
    ("press_ms", "hit"),
    [
        (1100, False),  # P's window (99.5 ms) is over, but stable hasn't missed it yet
        (1101, False),
        (1102, True),
    ],
)
def test_a_note_just_run_out_still_locks_in_stable(press_ms: int, hit: bool) -> None:
    # From real replays: presses 0.5 and 1.5 ms after a circle ran out didn't count; the
    # next closest, 3.5 ms after, did.
    osu = osu_file(obj(1000, P), obj(1100, Q))

    assert (run(osu, tap(press_ms, Q), stable=True)[1].result == "300") is hit
    # lazer has missed P by then: by time, not by the press on Q.
    p, q = run(osu, tap(press_ms, Q))
    assert (p.result, p.forced, q.result) == ("miss", False, "300")


@pytest.mark.parametrize(
    ("note_ms", "press_ms", "hit"),
    [
        (1510, 1480, False),  # the slider is still going (it ends at 1500)
        (1510, 1500, True),
        (1503, 1480, True),  # edge: within 3 ms of its end, it doesn't lock
        (1504, 1480, False),
    ],
)
def test_a_running_slider_locks_the_next_note_in_stable(
    note_ms: int, press_ms: int, hit: bool
) -> None:
    osu = osu_file(slider(140), obj(note_ms, Q))

    js = run(osu, tap(1000), tap(press_ms, Q), stable=True)

    assert (js[1].result != "miss") is hit
    assert run(osu, tap(1000), tap(press_ms, Q))[1].result != "miss"  # never in lazer


# ---------- Spinners ----------


def spin(turns: float, start: int = 2000, ms: int = 2000, key: int = M1) -> list[Frame]:
    """Spinning steadily for the whole spinner, a frame every 10 ms."""
    frames = [Frame(start + t, 256 + 80 * math.cos(2 * math.pi * turns * t / ms),
                    192 + 80 * math.sin(2 * math.pi * turns * t / ms), key)
              for t in range(0, ms + 1, 10)]  # fmt: skip
    return [*frames, Frame(start + ms + 10, 256, 192, 0)]


SPINNER = HitObject("spinner", 256, 192, 2000, False, end_time_ms=4000)  # OD 10: 7 turns


@pytest.mark.parametrize("stable", [False, True], ids=["lazer", "stable"])
@pytest.mark.parametrize(
    ("frames", "result"),
    [
        (spin(7.1), "300"),
        (spin(-7.1), "300"),  # either way round
        (spin(6.5), "100"),
        (spin(5.5), "50"),
        (spin(5), "miss"),
        ([], "miss"),
        (spin(7.1, key=0), "miss"),  # no key held
        (spin(7.1, start=0), "miss"),  # edge: before the spinner
    ],
)  # fmt: skip
def test_spinners(frames: list[Frame], result: str, stable: bool) -> None:
    [j] = run(osu_file(SPINNER), frames, stable=stable)

    assert j == Judgement(0, "spinner", 2000, j.result)  # no press, no timing
    assert j.result == result


def test_spinning_counts_up_to_477_turns_a_minute() -> None:
    # 2 s at 477 rpm is 15.9 turns, however fast the cursor goes (20 turns here).
    frames = spin(20)

    assert rotations(frames, [f.time_ms for f in frames], 2000, 4000) == pytest.approx(15.9)


@pytest.mark.parametrize(
    ("od", "ms", "turns"),
    [(0, 2000, 3), (5, 2000, 5), (10, 2000, 7), (10, 100, 0)],  # 7.5 turns: 7 whole ones
)
def test_spins_required(od: float, ms: float, turns: int) -> None:
    assert spins_required(od, ms) == turns


@pytest.mark.parametrize(
    ("spun", "required", "result"),
    [
        (10, 10, "300"), (9.1, 10, "100"), (9, 10, "50"), (7.6, 10, "50"), (7.5, 10, "miss"),
        (0, 0, "300"),  # edge: too short to ask for any
    ],
)  # fmt: skip
def test_spinner_result(spun: float, required: int, result: str) -> None:
    assert spinner_result(spun, required) == result


def test_judgements_come_in_map_order() -> None:
    js = run(osu_file(obj(1000), SPINNER, obj(5000)), tap(1000), spin(7.1), tap(5000))

    assert [(j.idx, j.kind, j.result) for j in js] == [
        (0, "circle", "300"), (1, "spinner", "300"), (2, "circle", "300")]  # fmt: skip
