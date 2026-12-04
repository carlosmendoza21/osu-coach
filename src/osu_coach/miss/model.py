"""Training the miss model, and measuring it on maps it has never seen.

Each map is held out in turn: the model learns from every other map and predicts that one.
Notes of one map are too alike to split (it would be tested on what it nearly learned),
and the same map played twice is held out together.

What a score is compared with matters as much as the score:
- "the player's average": the same chance for every note
- "logistic": a plain model on the same features, so trees have to earn their place
- "XGBoost, patterns only": without how far into the map a note is, so what's left is the
  patterns and not the player tiring (or maps ending hard)
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import XGBClassifier

from osu_coach.miss.features import FEATURES

Floats = NDArray[np.float64]
Bools = NDArray[np.bool_]
BOOTSTRAPS = 1000
BINS = 5


@dataclass(frozen=True)
class Dataset:
    """Every note of some replays: features, what the presses did, and which map."""

    x: Floats  # notes x FEATURES
    missed: Bools
    off: Bools  # outside the 300 window, or missed
    maps: NDArray[np.int64]  # the beatmap id of each note
    replays: int


Model = Callable[[], Any]  # makes a fresh, untrained model


def trees() -> Any:
    # Small and slow-learning: there are few misses, and big trees would learn the maps.
    return XGBClassifier(
        max_depth=2, n_estimators=100, learning_rate=0.05, min_child_weight=5, reg_lambda=5,
        subsample=0.8, colsample_bytree=0.8, random_state=0, n_jobs=1,
    )  # fmt: skip


def logistic() -> Any:
    return make_pipeline(
        SimpleImputer(keep_empty_features=True), StandardScaler(),
        LogisticRegression(C=0.1, max_iter=2000),
    )  # fmt: skip


MODELS: dict[str, tuple[Model, list[str]]] = {
    "logistic": (logistic, FEATURES),
    "XGBoost, patterns only": (trees, [f for f in FEATURES if f != "progress"]),
    "XGBoost": (trees, FEATURES),
}


def columns(x: Floats, names: Sequence[str]) -> Floats:
    return x[:, [FEATURES.index(n) for n in names]]


def held_out(data: Dataset, y: Bools, make: Model | None, names: Sequence[str]) -> Floats:
    """Each note's chance, predicted by a model trained on every other map. Without a
    model: how often it happened on the other maps."""
    chances = np.zeros(len(y))
    x = columns(data.x, names)
    for m in np.unique(data.maps):
        test = data.maps == m
        if make is None or not y[~test].any() or y[~test].all():
            chances[test] = y[~test].mean()
        else:
            chances[test] = make().fit(x[~test], y[~test]).predict_proba(x[test])[:, 1]
    return chances


def auc(y: Bools, chances: Floats) -> float | None:
    """How often a note it happened to was given a higher chance than one it didn't: 0.5
    is guessing, 1 is perfect. None if it happened to all of them, or to none."""
    return float(roc_auc_score(y, chances)) if y.any() and not y.all() else None


def auc_range(data: Dataset, y: Bools, chances: Floats) -> tuple[float, float]:
    """A 95% range for the AUC: the maps drawn again at random, many times (whole maps, as
    notes of one map aren't independent)."""
    rng = np.random.default_rng(0)
    by_map = [np.flatnonzero(data.maps == m) for m in np.unique(data.maps)]
    aucs = []
    for _ in range(BOOTSTRAPS):
        picked = np.concatenate([by_map[i] for i in rng.integers(0, len(by_map), len(by_map))])
        if (a := auc(y[picked], chances[picked])) is not None:
            aucs.append(a)
    low, high = np.percentile(aucs, [2.5, 97.5])
    return float(low), float(high)


@dataclass(frozen=True)
class Score:
    name: str
    auc: float | None  # None for the average: it ranks nothing
    low: float | None
    high: float | None
    log_loss: float  # how surprised the chances were by what happened: lower is better
    circles: float | None = None  # the AUC among circles only
    sliders: float | None = None


@dataclass(frozen=True)
class Bin:
    """Notes with similar chances: how often it was predicted and how often it happened."""

    notes: int
    predicted: float
    happened: float


@dataclass(frozen=True)
class Result:
    target: str
    count: int  # how many notes it happened to
    notes: int
    scores: list[Score]
    calibration: list[Bin] = field(default_factory=list)  # of the last model


def calibration(y: Bools, chances: Floats, bins: int = BINS) -> list[Bin]:
    """The notes in order of their chance, in equal groups."""
    order = np.argsort(chances, kind="stable")
    return [
        Bin(len(part), float(chances[part].mean()), float(y[part].mean()))
        for part in np.array_split(order, bins)
        if len(part)
    ]


def evaluate(data: Dataset, target: str, y: Bools) -> Result:
    """Every model's held-out score for one target."""
    average = held_out(data, y, None, [])
    scores = [Score("the player's average", None, None, None, float(log_loss(y, average)))]
    slider = data.x[:, FEATURES.index("slider")] == 1
    chances = average
    for name, (make, names) in MODELS.items():
        chances = held_out(data, y, make, names)
        low, high = auc_range(data, y, chances)
        scores.append(
            Score(name, auc(y, chances), low, high, float(log_loss(y, chances)),
                  auc(y[~slider], chances[~slider]), auc(y[slider], chances[slider]))
        )  # fmt: skip
    return Result(target, int(y.sum()), len(y), scores, calibration(y, chances))
