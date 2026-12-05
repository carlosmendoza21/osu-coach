"""Why the miss model gives a note its chance: SHAP values, from XGBoost itself.

For each note, SHAP splits the model's prediction (in log-odds) into one part per feature:
how much knowing that feature moved this note's chance up or down, against the model's
average. The parts add up exactly to the prediction. Averaged over notes in a range of a
feature (say, under 160 ms since the last note), a part says how that range moves the
odds of a miss, the other features being what they are.

This explains the model, not the player: a feature can stand in for something else that
goes with it (late in a map is also where maps get hard). Which features matter is checked
for steadiness too: a model is trained again with each map left out, and a feature that is
only important in some of them shouldn't be read much into.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import xgboost

from osu_coach.miss.features import FEATURES
from osu_coach.miss.model import Bools, Dataset, Floats, trees

RANGES = 5  # each feature's notes in about five equal groups
TOP = 5  # a feature is steady if it's among this many in most models


def contributions(model: Any, x: Floats) -> Floats:
    """Each note's SHAP values (notes x features), in log-odds; with the model's base value
    they add up to its prediction for the note."""
    values: Floats = model.get_booster().predict(xgboost.DMatrix(x), pred_contribs=True)
    return values[:, :-1]  # the last column is the base value, the same for every note


@dataclass(frozen=True)
class Range:
    low: float  # NaN for notes where the feature isn't defined
    high: float
    notes: int
    odds: float  # how this range moves the odds of a miss: x1.5 is half as likely again
    rate: float  # how often notes in it were missed


@dataclass(frozen=True)
class Effect:
    feature: str
    importance: float  # the mean size of its SHAP values: how much it moves predictions
    steady: int  # in how many of the leave-one-map-out models it was among the top
    models: int
    ranges: list[Range]

    @property
    def riskiest(self) -> Range:
        return max(self.ranges, key=lambda r: r.odds)

    @property
    def safest(self) -> Range:
        return min(self.ranges, key=lambda r: r.odds)


def ranges(values: Floats, shap: Floats, y: Bools, count: int = RANGES) -> list[Range]:
    """A feature's notes in about `count` groups of equal size, in order of value, then the
    notes without a value. A value that a group's worth of notes share is a group of its
    own (0 quick notes in a row, a whole beat, yes or no), so it isn't merged with others.
    """
    known = ~np.isnan(values)
    groups: list[Bools] = []
    if known.any():
        share = known.sum() / count
        common, counts = np.unique(values[known], return_counts=True)
        alone = common[counts >= share]
        groups += [known & (values == v) for v in alone]
        rest = known & ~np.isin(values, alone)
        if rest.any():
            pieces = count - len(alone)
            edges = np.unique(np.quantile(values[rest], np.linspace(0, 1, max(pieces, 1) + 1)))
            # Each group up to and including its top edge; the first takes its low edge too.
            which = np.clip(np.searchsorted(edges, values, side="left"), 1, max(len(edges) - 1, 1))
            groups += [rest & (which == g) for g in range(1, max(len(edges), 2))]
        groups = sorted((g for g in groups if g.any()), key=lambda g: float(values[g].min()))
    if (~known).any():
        groups.append(~known)
    return [
        Range(float(values[g].min()), float(values[g].max()), int(g.sum()),
              float(np.exp(shap[g].mean())), float(y[g].mean()))
        for g in groups
    ]  # fmt: skip


def top_features(model: Any, x: Floats, top: int = TOP) -> set[str]:
    importance = np.abs(contributions(model, x)).mean(axis=0)
    return {FEATURES[i] for i in np.argsort(-importance, kind="stable")[:top]}


def explain(data: Dataset, y: Bools, make: Callable[[], Any] = trees) -> list[Effect]:
    """Each feature's effect in a model trained on every note, most important first, with
    how steady its importance is when each map is left out in turn."""
    model = make().fit(data.x, y)
    shap = contributions(model, data.x)
    importance = np.abs(shap).mean(axis=0)
    maps = np.unique(data.maps)
    counts = dict.fromkeys(FEATURES, 0)
    for m in maps:
        keep = data.maps != m
        for name in top_features(make().fit(data.x[keep], y[keep]), data.x[keep]):
            counts[name] += 1
    effects = [
        Effect(name, float(importance[i]), counts[name], len(maps),
               ranges(data.x[:, i], shap[:, i], y))
        for i, name in enumerate(FEATURES)
    ]  # fmt: skip
    return sorted(effects, key=lambda e: -e.importance)
