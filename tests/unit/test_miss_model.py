"""Unit tests for osu_coach.miss: held-out scoring, its report and the command, on made-up
notes whose misses follow a known rule. No database; data loading is tested against
Postgres in tests/integration/test_miss_live.py."""

import asyncio
from datetime import date
from pathlib import Path
from typing import Any, ClassVar, cast

import numpy as np
import pytest

from osu_coach.miss import __main__ as cli
from osu_coach.miss import model
from osu_coach.miss.data import ReplayCount
from osu_coach.miss.features import FEATURES
from osu_coach.miss.model import (
    Bin,
    Dataset,
    Result,
    Score,
    auc,
    auc_range,
    calibration,
    evaluate,
    held_out,
)
from osu_coach.miss.report import build_report

save_for_real = cli.save  # before any test replaces it
SPEED, SLIDER, PROGRESS = (FEATURES.index(n) for n in ("speed", "slider", "progress"))


@pytest.fixture(autouse=True)
def few_draws(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model, "BOOTSTRAPS", 40)  # 1000 takes seconds, and shows no more here


def dataset(maps: int = 8, notes: int = 150, rule: str = "speed") -> Dataset:
    """Notes with random features. A fast note (or one late in the map) is missed half the
    time, the others one time in fifty; `rule` "none": all one time in ten."""
    rng = np.random.default_rng(5)
    x = rng.random((maps * notes, len(FEATURES)))
    x[:, SLIDER] = rng.random(len(x)) < 0.4
    risky = x[:, {"speed": SPEED, "progress": PROGRESS, "none": SPEED}[rule]] > 0.8
    chance = np.where(risky, 0.5, 0.02) if rule != "none" else np.full(len(x), 0.1)
    missed = rng.random(len(x)) < chance
    off = missed | (rng.random(len(x)) < 0.1)
    return Dataset(x, missed, off, np.repeat(np.arange(maps) + 100, notes), maps)


# ---------- Holding maps out ----------


class Spy:
    """Remembers what it was trained on; its chance is the share it happened to."""

    trained: ClassVar[list[tuple[int, int]]] = []

    def fit(self, x: Any, y: Any) -> "Spy":
        self.rate = float(y.mean())
        Spy.trained.append((len(x), x.shape[1]))
        return self

    def predict_proba(self, x: Any) -> Any:
        return np.column_stack([np.full(len(x), 1 - self.rate), np.full(len(x), self.rate)])


def test_each_map_is_predicted_from_the_others_only() -> None:
    # Map 1 is always missed, 2 and 3 never: a model that had seen map 1 would know.
    maps = np.array([1, 1, 2, 2, 2, 3])
    y = maps == 1
    data = Dataset(np.zeros((6, len(FEATURES))), y, y, maps, 3)
    y2 = np.array([True, True, False, True, False, False])
    Spy.trained = []

    chances = held_out(data, y2, Spy, ["speed", "run"])

    assert chances == pytest.approx([1 / 4, 1 / 4, 2 / 3, 2 / 3, 2 / 3, 3 / 5])
    assert Spy.trained == [(4, 2), (3, 2), (5, 2)]  # notes of the other maps, two features


def test_the_average_needs_no_model() -> None:
    data = dataset()
    chances = held_out(data, data.missed, None, [])

    here = data.maps == 100
    assert chances[here] == pytest.approx(data.missed[~here].mean())


def test_nothing_to_learn_from_the_other_maps() -> None:
    # Edge: every miss is on the map held out; a model can't train on none.
    maps = np.array([1, 1, 2, 2])
    y = np.array([True, False, False, False])
    data = Dataset(np.zeros((4, len(FEATURES))), y, y, maps, 2)

    assert list(held_out(data, y, Spy, ["speed"])[:2]) == [0, 0]


# ---------- Scores ----------


def test_auc() -> None:
    y = np.array([False, False, True, True])

    assert auc(y, np.array([0.1, 0.2, 0.3, 0.4])) == 1
    assert auc(y, np.array([0.4, 0.3, 0.2, 0.1])) == 0
    assert auc(y, np.array([0.1, 0.3, 0.2, 0.4])) == 0.75  # 3 of the 4 pairs the right way
    assert auc(np.array([True, True]), np.array([0.1, 0.2])) is None  # edge: no pairs


def test_the_range_is_over_maps_and_the_same_each_time() -> None:
    data = dataset()
    chances = held_out(data, data.missed, None, []) + data.x[:, SPEED]
    low, high = auc_range(data, data.missed, chances)

    middle = auc(data.missed, chances)
    assert middle is not None and low < middle < high
    assert auc_range(data, data.missed, chances) == (low, high)
    # Copies of one map say nothing new: drawn by map, there is no spread at all.
    one = data.maps == 100
    copies = Dataset(np.tile(data.x[one], (4, 1)), np.tile(data.missed[one], 4),
                     np.tile(data.off[one], 4), np.repeat([1, 2, 3, 4], one.sum()), 4)  # fmt: skip
    low, high = auc_range(copies, copies.missed, np.tile(chances[one], 4))
    assert low == pytest.approx(high)


def test_calibration_groups_notes_by_their_chance() -> None:
    chances = np.array([0.9, 0.1, 0.2, 0.8, 0.3])
    y = np.array([True, False, False, False, True])

    got = calibration(y, chances, bins=2)

    assert [(b.notes, round(b.predicted, 3), round(b.happened, 3)) for b in got] == [
        (3, 0.2, 0.333),  # 0.1, 0.2, 0.3: the safest first
        (2, 0.85, 0.5),
    ]
    assert len(calibration(y[:2], chances[:2], bins=5)) == 2  # edge: no empty groups


def scores(r: Result) -> dict[str, Score]:
    return {s.name: s for s in r.scores}


def test_a_rule_in_the_notes_is_found() -> None:
    data = dataset()
    r = evaluate(data, "Missed", data.missed)

    assert (r.count, r.notes) == (int(data.missed.sum()), len(data.missed))
    assert [s.name for s in r.scores] == ["the player's average", *model.MODELS]
    best = scores(r)["XGBoost"]
    assert best.auc is not None and best.auc > 0.8
    assert best.low is not None and best.high is not None and best.low < best.auc < best.high
    assert best.circles is not None and best.sliders is not None
    assert best.log_loss < scores(r)["the player's average"].log_loss
    # The riskiest fifth: about half were missed, and it said so.
    assert r.calibration[-1].happened == pytest.approx(0.5, abs=0.12)
    assert r.calibration[-1].predicted == pytest.approx(0.5, abs=0.12)


def test_misses_at_random_arent_predicted() -> None:
    data = dataset(rule="none")

    best = scores(evaluate(data, "Missed", data.missed))["XGBoost"]
    assert best.auc is not None and 0.35 < best.auc < 0.6


def test_patterns_only_doesnt_know_the_place_in_the_map() -> None:
    data = dataset(rule="progress")
    s = scores(evaluate(data, "Missed", data.missed))

    everything, patterns = s["XGBoost"].auc, s["XGBoost, patterns only"].auc
    assert everything is not None and everything > 0.8
    assert patterns is not None and patterns < 0.6


def test_undefined_features_are_fine() -> None:
    # A map's first note has no distance or gap: both kinds of model must take NaN.
    data = dataset()
    data.x[::10, FEATURES.index("travel")] = np.nan

    assert all(s.auc for s in evaluate(data, "Missed", data.missed).scores[1:])


# ---------- The report ----------


def test_the_report() -> None:
    result = Result("Missed notes", 20, 1000,
                    [Score("the player's average", None, None, None, 0.1),
                     Score("XGBoost", 0.764, 0.71, 0.82, 0.08, 0.78, None)],
                    [Bin(500, 0.004, 0.005), Bin(500, 0.036, 0.035)])  # fmt: skip
    text = build_report("peppy", dataset(maps=3, notes=10), [result], date(2026, 1, 2))

    assert "Built 2026-01-02 by `python -m osu_coach.miss peppy` from 3 of" in text
    assert "peppy's replays on 3 maps" in text
    assert "20 of 1000 notes (2.0%)." in text
    assert "| the player's average | - | - | - | - | 0.1000 |" in text
    assert "| XGBoost | 0.76 | 0.71 to 0.82 | 0.78 | - | 0.0800 |" in text
    assert "| 500 | 0.4% | 0.5% |\n| 500 | 3.6% | 3.5% |" in text


# ---------- The command ----------


def fake_read(monkeypatch: pytest.MonkeyPatch, data: Dataset | None,
              osu_id: int | None = 2) -> list[tuple[str, Any]]:  # fmt: skip
    """The command with made-up data and no database: what it would keep is recorded
    (kept for player `osu_id`; None: a player never synced), and any connection fails."""
    kept: list[tuple[str, Any]] = []

    async def read(player: str | None) -> tuple[list[ReplayCount], Dataset | None]:
        return ([ReplayCount("peppy", 20)], None) if player is None else ([], data)

    async def save(player: str, model: Any) -> int | None:
        kept.append((player, model))
        return osu_id

    def no_database(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a unit test reached for the database")

    monkeypatch.setattr(cli, "read", read)
    monkeypatch.setattr(cli, "save", save)
    monkeypatch.setattr(cli, "create_async_engine", no_database)
    return kept


def test_the_command_writes_the_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    kept = fake_read(monkeypatch, dataset())
    out = tmp_path / "new" / "MISS.md"

    assert cli.main(["peppy", "--out", str(out)]) == 0

    raw = out.read_bytes()
    assert raw.startswith(b"# Miss model\n") and b"\r\n" not in raw
    assert b"## Missed notes" in raw and b"## Notes hit outside the 300 window" in raw
    printed = capsys.readouterr().out
    assert "XGBoost" in printed
    # And kept for the coach, for the player asked about.
    [(player, model)] = kept
    assert (player, model.maps, len(model.effects)) == ("peppy", 8, len(FEATURES))
    assert printed.endswith("kept for the coach: player 2\n")


def test_a_player_never_synced_isnt_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_read(monkeypatch, dataset(), osu_id=None)

    assert cli.main(["peppy", "--out", str(tmp_path / "MISS.md")]) == 0  # the report is written
    assert capsys.readouterr().out.endswith(
        "not kept for the coach: peppy isn't a synced player (search for them)\n"
    )


def test_unit_tests_never_reach_the_database(monkeypatch: pytest.MonkeyPatch) -> None:
    # The command's own save, unreplaced, would connect: here that fails instead.
    fake_read(monkeypatch, dataset())
    with pytest.raises(AssertionError, match="reached for the database"):
        asyncio.run(save_for_real("peppy", cast(Any, None)))


def test_without_a_player_it_lists_them(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_read(monkeypatch, None)

    assert cli.main([]) == 0
    assert capsys.readouterr().out == "peppy: 20\n"


def without_misses(data: Dataset, keep_on: int) -> Dataset:
    """Misses on one map only."""
    missed = data.missed & (data.maps == keep_on)
    return Dataset(data.x, missed, data.off, data.maps, data.replays)


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (Dataset(np.zeros((0, len(FEATURES))), np.zeros(0, bool), np.zeros(0, bool),
                 np.zeros(0, int), 0), "no analyzed replays by peppy"),
        (dataset(maps=4), "peppy has replays on 4 map(s): at least 5 are needed"),
        (without_misses(dataset(), 100), "peppy has too few misses to learn from"),
    ],
    ids=["no-replays", "few-maps", "misses-on-one-map"],
)  # fmt: skip
def test_too_little_to_learn_from(
    data: Dataset, why: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    fake_read(monkeypatch, data)
    out = tmp_path / "MISS.md"

    assert cli.main(["peppy", "--out", str(out)]) == 1
    assert capsys.readouterr().out.strip() == why
    assert not out.exists()  # an earlier report isn't replaced


def test_five_maps_are_enough() -> None:
    assert cli.problem("peppy", dataset(maps=5)) is None  # edge
