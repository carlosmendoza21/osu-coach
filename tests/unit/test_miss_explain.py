"""Unit tests for the miss model's explanations (osu_coach.miss.explain) and their part of
the report: SHAP values that add up, notes grouped by a feature's value, how steady each
feature is, and how it's all written. On made-up notes (tests/unit/test_miss_model.py's)."""

import math
from datetime import date
from typing import Any

import numpy as np
import pytest

from osu_coach.miss import __main__ as cli
from osu_coach.miss.explain import Effect, Range, contributions, explain, ranges, top_features
from osu_coach.miss.features import FEATURES
from osu_coach.miss.model import trees
from osu_coach.miss.reasons import LABELS
from osu_coach.miss.report import build_report, range_text
from tests.unit.test_miss_model import dataset, fake_read, few_draws

__all__ = ["few_draws"]  # the fixture, shared


# ---------- SHAP values ----------


def test_shap_values_add_up_to_the_prediction() -> None:
    data = dataset()
    model = trees().fit(data.x, data.missed)

    shap = contributions(model, data.x)

    assert shap.shape == data.x.shape  # one per feature, without the base value
    margin = model.get_booster().predict(__import__("xgboost").DMatrix(data.x), output_margin=True)
    base = margin - shap.sum(axis=1)
    assert base == pytest.approx(np.full(len(base), base[0]), abs=1e-4)  # the same for all


def test_the_rule_is_what_the_model_looks_at() -> None:
    data = dataset()
    model = trees().fit(data.x, data.missed)

    assert "speed" in top_features(model, data.x)
    assert top_features(model, data.x, top=1) == {"speed"}


# ---------- Ranges ----------


def r(low: float, high: float, notes: int) -> tuple[float, float, int]:
    return (low, high, notes)


@pytest.mark.parametrize(
    ("values", "want"),
    [
        (list(range(1, 11)), [r(1, 2, 2), r(3, 4, 2), r(5, 6, 2), r(7, 8, 2), r(9, 10, 2)]),
        # A value shared by a group's worth of notes is a group alone, not merged.
        ([0] * 6 + [1] * 4, [r(0, 0, 6), r(1, 1, 4)]),
        ([0] * 8 + [1, 2, 3, 12], [r(0, 0, 8), r(1, 1, 1), r(2, 2, 1), r(3, 3, 1), r(12, 12, 1)]),
        ([7] * 4, [r(7, 7, 4)]),  # edge: one value
        # The other 5 notes share the 4 groups left.
        (
            [2] * 5 + list(range(10, 15)),
            [r(2, 2, 5), r(10, 11, 2), r(12, 12, 1), r(13, 13, 1), r(14, 14, 1)],
        ),
    ],
    ids=["even", "yes-or-no", "mostly-zero", "one-value", "common-and-spread"],
)
def test_notes_grouped_by_value(values: list[float], want: list[tuple[float, float, int]]) -> None:
    v = np.array(values, dtype=np.float64)
    got = ranges(v, np.zeros(len(v)), np.zeros(len(v), dtype=np.bool_))

    assert [(g.low, g.high, g.notes) for g in got] == want
    assert sum(g.notes for g in got) == len(v)  # every note once


def test_a_value_shared_by_a_groups_worth_is_alone() -> None:
    # Edge: 20 notes in 5 groups is 4 a group; 5 notes share 0, just over that.
    v = np.array([0.0] * 5 + list(range(1, 16)))
    got = ranges(v, np.zeros(20), np.zeros(20, dtype=np.bool_))

    assert (got[0].low, got[0].high, got[0].notes) == (0, 0, 5)
    assert got[1].low == 1 and len(got) == 5


def test_notes_without_a_value_come_last() -> None:
    v = np.array([1, 2, np.nan, 3, np.nan])
    got = ranges(v, np.zeros(5), np.zeros(5, dtype=np.bool_), count=3)

    assert [g.notes for g in got] == [1, 1, 1, 2]
    assert math.isnan(got[-1].low) and math.isnan(got[-1].high)
    only_missing = ranges(np.array([np.nan, np.nan]), np.zeros(2), np.zeros(2, dtype=np.bool_))
    assert [g.notes for g in only_missing] == [2]  # edge: no values at all


def test_a_groups_odds_and_misses() -> None:
    # The odds: e to the mean SHAP value (log-odds) of the group's notes.
    v = np.array([1.0, 1.0, 9.0, 9.0])
    shap = np.array([0.0, math.log(4), -math.log(2), -math.log(2)])
    y = np.array([True, False, False, False])

    low, high = ranges(v, shap, y, count=2)

    assert low.odds == pytest.approx(2)  # e^(log 4 / 2)
    assert low.rate == 0.5
    assert high.odds == pytest.approx(0.5)
    assert high.rate == 0


# ---------- Explaining a model ----------


def effects_by_name(effects: list[Effect]) -> dict[str, Effect]:
    return {e.feature: e for e in effects}


def test_explaining_a_rule() -> None:
    data = dataset()

    effects = explain(data, data.missed)

    assert effects[0].feature == "speed"  # most important first
    importances = [e.importance for e in effects]
    assert importances == sorted(importances, reverse=True)
    assert len(effects) == len(FEATURES)
    speed = effects_by_name(effects)["speed"]
    assert (speed.steady, speed.models) == (8, 8)  # among the top with any map left out
    # Fast notes (the top fifth) raise the odds, slow ones lower them.
    assert speed.riskiest.low >= 0.75 and speed.riskiest.odds > 3
    assert speed.safest.high <= 0.8 and speed.safest.odds < 1
    # The other 4 places in each model's top 5 go to features with nothing to do with
    # misses: steadiness alone doesn't tell them apart, but their notes' odds barely move.
    noise = [e for e in effects if e.feature != "speed"]
    assert sum(e.steady for e in noise) == 8 * 4
    assert all(0.5 < g.odds < 2 for e in noise for g in e.ranges)


class Counting:
    """trees(), counting the models made: one for the explanation, one per map left out."""

    made = 0

    def __call__(self) -> Any:
        Counting.made += 1
        return trees()


def test_one_model_per_map_left_out() -> None:
    Counting.made = 0
    explain(dataset(maps=6), dataset(maps=6).missed, Counting())

    assert Counting.made == 1 + 6


def test_riskiest_and_safest() -> None:
    a, b, c = Range(0, 1, 5, 0.8, 0.1), Range(2, 3, 5, 1.5, 0.2), Range(4, 5, 5, 1.1, 0.1)
    e = Effect("speed", 0.2, 5, 8, [a, b, c])

    assert (e.riskiest, e.safest) == (b, a)


# ---------- The report ----------


@pytest.mark.parametrize(
    ("feature", "low", "high", "text"),
    [
        ("gap_ms", 66, 162, "66 to 162 ms"),  # the unit once
        ("gap_ms", 120, 120, "120 ms"),
        ("travel", 0.04, 0.48, "0.0 to 0.5 diameters"),
        ("progress", 0.82, 1, "82% to 100%"),
        ("slider", 1, 1, "yes"),
        ("after_slider", 0, 0, "no"),
        ("run", 3, 12, "3 to 12"),
        ("speed", 14.2, 38.4, "14 to 38 diameters/s"),
        ("angle", 129, 180, "129° to 180°"),
        ("travel", math.nan, math.nan, "none"),
    ],
)
def test_range_text(feature: str, low: float, high: float, text: str) -> None:
    assert range_text(feature, Range(low, high, 1, 1, 0)) == text


def test_every_feature_has_a_label() -> None:
    assert set(LABELS) == set(FEATURES)


def effect(feature: str, steady: int, ranges_: list[Range]) -> Effect:
    return Effect(feature, 0.3, steady, 20, ranges_)


def test_the_reports_why_section() -> None:
    gap = effect(
        "gap_ms", 20, [Range(66, 162, 1291, 1.36, 0.033), Range(327, 353, 1352, 0.58, 0.004)]
    )
    run = effect("run", 10, [Range(0, 0, 5559, 0.93, 0.015), Range(3, 12, 208, 2.36, 0.04)])
    text = build_report("peppy", dataset(maps=3, notes=10), [], date(2026, 1, 2), [gap, run])

    assert "## Why: what the model looks at (missed notes)" in text
    assert ("| Time since the last note | 0.300 | 20 of 20 | 327 to 353 ms (1352): x0.58 | "
            "66 to 162 ms (1291): x1.36 |") in text  # fmt: skip
    assert (
        "| Quick notes in a row | 0.300 | 10 of 20 | 0 (5559): x0.93 | 3 to 12 (208): x2.36 |"
        in text
    )
    # Ranges in full only for steady features: over half of the models, so not 10 of 20.
    assert "### Time since the last note\n\n| Notes | Count | Odds of a miss | Missed |" in text
    assert "| 66 to 162 ms | 1291 | x1.36 | 3.3% |" in text
    assert "### Quick notes in a row" not in text


def test_no_why_section_without_effects() -> None:
    text = build_report("peppy", dataset(maps=3, notes=10), [], date(2026, 1, 2))
    assert "## Why" not in text


def test_the_command_explains_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_read(monkeypatch, dataset())
    out = tmp_path / "MISS.md"

    assert cli.main(["peppy", "--out", str(out)]) == 0

    printed = capsys.readouterr().out
    assert "what raises the chance of a miss, steadily:\n  speed " in printed
    assert "### Speed needed" in out.read_text(encoding="utf-8")
