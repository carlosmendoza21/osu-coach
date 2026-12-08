"""Unit tests for osu_coach.miss.reasons: which reasons the coach tells a player and how it
words them, the saved model the app reads, and the reasons in the coach's report (the
template's, a model's words merged in, and an eval case)."""

import math
from dataclasses import replace

import numpy as np
import pytest

from osu_coach.coach import template_report
from osu_coach.coach_llm import Written, merge
from osu_coach.evals.cases import load_facts, save_facts
from osu_coach.miss.__main__ import saved_model
from osu_coach.miss.explain import Effect, Range
from osu_coach.miss.model import Result, Score
from osu_coach.miss.reasons import (
    LABELS,
    NOTES,
    YES_NO_NOTES,
    MissModel,
    SavedEffect,
    SavedRange,
    coaching_reasons,
    notes_text,
)
from tests.unit.test_coach import facts
from tests.unit.test_coach_llm import written
from tests.unit.test_miss_model import dataset


def rng(low: float | None, high: float | None, odds: float, notes: int = 500,
        rate: float = 0.03) -> SavedRange:  # fmt: skip
    return SavedRange(low=low, high=high, notes=notes, odds=odds, rate=rate)


def effect(feature: str, odds: float = 1.5, steady: int = 20, notes: int = 500,
           low: float = 66, high: float = 162) -> SavedEffect:  # fmt: skip
    """A feature whose riskiest range is low to high, with a safe range and a missing one."""
    ranges = [rng(low, high, odds, notes), rng(high + 1, high + 100, 0.6), rng(None, None, 9.0, 3)]
    return SavedEffect(feature=feature, importance=0.3, steady=steady, models=20, ranges=ranges)


def model(*effects: SavedEffect, auc_low: float = 0.7) -> MissModel:
    return MissModel(replays=20, maps=20, notes=6460, missed=113, auc=0.76, auc_low=auc_low,
                     auc_high=0.82, effects=list(effects))  # fmt: skip


def told(m: MissModel | None) -> list[str]:
    return [r.feature for r in coaching_reasons(m)]


# ---------- Which reasons ----------


def test_a_reason_and_its_words() -> None:
    [r] = coaching_reasons(model(effect("gap_ms", odds=1.36, notes=1291)))

    assert r.text == "Notes 66 to 162 ms after the last one: 3.0% of 1291 missed (x1.36 the odds)."
    assert (r.feature, r.odds, r.rate, r.notes) == ("gap_ms", 1.36, 0.03, 1291)


@pytest.mark.parametrize(
    ("m", "features"),
    [
        (model(effect("gap_ms")), ["gap_ms"]),
        (None, []),  # no model trained
        (model(effect("gap_ms"), auc_low=0.5), []),  # edge: maybe no better than guessing
        (model(effect("gap_ms"), auc_low=0.51), ["gap_ms"]),
        (model(effect("gap_ms", steady=10)), []),  # edge: half the models isn't most
        (model(effect("gap_ms", steady=11)), ["gap_ms"]),
        (model(effect("gap_ms", odds=1.19)), []),  # edge: under a fifth more likely
        (model(effect("gap_ms", odds=1.2)), ["gap_ms"]),
        (model(effect("gap_ms", notes=99)), []),  # edge: too few notes show it
        (model(effect("gap_ms", notes=100)), ["gap_ms"]),
    ],
)  # fmt: skip
def test_when_a_reason_is_told(m: MissModel | None, features: list[str]) -> None:
    assert told(m) == features


def test_notes_without_a_value_are_never_the_reason() -> None:
    # Their odds are the highest here (x9), but "notes with no value" says nothing.
    [r] = coaching_reasons(model(effect("travel", odds=1.3)))
    assert r.odds == 1.3
    only_missing = SavedEffect(feature="travel", importance=0.3, steady=20, models=20,
                               ranges=[rng(None, None, 9.0)])  # fmt: skip
    assert told(model(only_missing)) == []


def test_the_strongest_three_first() -> None:
    m = model(effect("travel", 1.3), effect("progress", 1.6), effect("run", 1.25),
              effect("next_travel", 1.5))  # fmt: skip

    assert told(m) == ["progress", "next_travel", "travel"]


def test_one_reason_per_idea() -> None:
    # Time since the last note, in ms or in beats, and the time or speed to get there:
    # one idea, told once (the strongest). Distance from and to a note are two.
    m = model(effect("beat_fraction", 1.32), effect("gap_ms", 1.36), effect("free_ms", 1.4),
              effect("speed", 1.3), effect("travel", 1.23),
              effect("next_travel", 1.26))  # fmt: skip

    assert told(m) == ["free_ms", "next_travel", "travel"]


# ---------- Words ----------


@pytest.mark.parametrize(
    ("feature", "low", "high", "text"),
    [
        ("travel", 2.5, 5.8, "Notes after a move of 2.5 to 5.8 diameters"),
        ("next_travel", 2.53, 5.76, "Notes just before a move of 2.5 to 5.8 diameters"),
        ("progress", 0.82, 1, "Notes 82% to 100% of the way into a map"),
        ("beat_fraction", 0.25, 0.5, "Notes 0.25 to 0.50 beats after the last one"),
        ("run", 3, 12, "Quick notes 3 to 12 in a row"),
        ("bpm", 185, 262, "Notes at 185 to 262 BPM"),
        ("slider", 1, 1, "Slider heads"),
        ("slider", 0, 0, "Circles"),
        ("after_slider", 1, 1, "Notes right after a slider"),
        ("after_slider", 0, 0, "Notes not right after a slider"),
    ],
)
def test_notes_text(feature: str, low: float, high: float, text: str) -> None:
    assert notes_text(feature, rng(low, high, 1.5)) == text


def test_every_feature_has_words() -> None:
    assert set(NOTES) | set(YES_NO_NOTES) == set(LABELS)
    assert not set(NOTES) & set(YES_NO_NOTES)


# ---------- What's saved ----------


def test_a_saved_model_round_trips_through_json() -> None:
    m = model(effect("gap_ms"))

    assert MissModel.model_validate_json(m.model_dump_json()) == m


def test_what_the_command_saves() -> None:
    data = dataset(maps=6, notes=100)
    missed = Result("Missed notes", 40, 600,
                    [Score("the player's average", None, None, None, 0.1),
                     Score("logistic", 0.72, 0.65, 0.80, 0.09),
                     Score("XGBoost", 0.76, 0.71, 0.82, 0.08)])  # fmt: skip
    effects = [Effect("gap_ms", 0.4, 6, 6, [Range(66, 162, 500, 1.36, 0.033),
                                            Range(math.nan, math.nan, 3, 0.6, 0.0)])]  # fmt: skip

    m = saved_model(data, missed, effects)

    assert (m.replays, m.maps, m.notes, m.missed) == (6, 6, 600, 40)
    assert (m.auc, m.auc_low, m.auc_high) == (0.76, 0.71, 0.82)  # the last model's score
    [e] = m.effects
    assert (e.feature, e.importance, e.steady, e.models) == ("gap_ms", 0.4, 6, 6)
    # NaN isn't JSON: notes without a value are kept with no range.
    assert e.ranges[1] == SavedRange(low=None, high=None, notes=3, odds=0.6, rate=0.0)
    assert "NaN" not in m.model_dump_json()
    assert np.isfinite(e.ranges[0].odds)


# ---------- In the coach's report ----------


def test_the_template_report_has_the_reasons() -> None:
    f = replace(facts(), miss=model(effect("gap_ms", 1.36), effect("progress", 1.64)))

    report = template_report(f)

    assert [r.feature for r in report.miss_reasons] == ["progress", "gap_ms"]


def test_no_model_no_reasons() -> None:
    assert template_report(facts()).miss_reasons == []


def test_a_models_words_keep_codes_reasons() -> None:
    # A model writes the summary, explanations and plan; the reasons are code's facts.
    f = replace(facts(), miss=model(effect("gap_ms", 1.36)))
    template = template_report(f)

    report = merge(template, Written.model_validate(written()))

    assert report.source == "llm"
    assert report.miss_reasons == template.miss_reasons != []


def test_an_eval_case_keeps_the_model() -> None:
    f = replace(facts(), miss=model(effect("gap_ms")))

    assert load_facts(save_facts(f)).miss == f.miss
    assert load_facts(save_facts(facts())).miss is None
