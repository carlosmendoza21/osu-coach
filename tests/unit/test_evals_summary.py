"""Unit tests for the eval report (evals/REPORT.md) and re-checking saved reports, and the
recheck and summarize commands. Saved results are built by hand in a temporary folder;
no database and no model. The last test checks the committed REPORT.md is up to date.
"""

import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from osu_coach.coach import Report, template_report
from osu_coach.evals import __main__ as cli
from osu_coach.evals.cases import CASES_DIR, Case, read_cases, write_case
from osu_coach.evals.checks import check_case
from osu_coach.evals.results import (
    HAND_GRADES_DIR,
    RESULTS_DIR,
    SavedCheck,
    SavedReport,
    hand_grade_path,
    judgement_path,
    report_path,
    write_json,
)
from osu_coach.evals.summary import (
    REPORT_PATH,
    Difference,
    build_report,
    pct,
    recheck,
    writers,
)
from tests.unit.test_evals import case, facts, practice_map
from tests.unit.test_evals_judge import hand, judgement

NOW = datetime(2026, 1, 2, tzinfo=UTC)


def saved(c: Case, report: Report | None = None, writer: str = "", seconds: float = 0.5,
          checks: list[SavedCheck] | None = None) -> SavedReport:  # fmt: skip
    """A saved report with the checks it gets today, unless given others."""
    r = report or template_report(facts(practice=c.practice.maps))
    if checks is None:
        checks = [SavedCheck(name=x.name, passed=x.passed, detail=x.detail, value=x.value)
                  for x in check_case(c, r).checks]  # fmt: skip
    return SavedReport(case=c.name, writer=writer, seconds=seconds, report=r, checks=checks)


Change = Callable[[list[SavedCheck]], list[SavedCheck]]


def flipped(checks: list[SavedCheck], i: int) -> list[SavedCheck]:
    out = list(checks)
    out[i] = out[i].model_copy(update={"passed": not out[i].passed})
    return out


# ---------- writers ----------


def test_writers_are_folders_with_saved_reports(tmp_path: Path) -> None:
    c = case()
    write_json(report_path("ollama:qwen3:8b", c.name, tmp_path), saved(c))
    write_json(report_path("", c.name, tmp_path), saved(c))
    write_json(judgement_path("ollama:x", c.name, tmp_path), judgement())  # judged only
    (tmp_path / "empty").mkdir()

    assert writers(tmp_path) == ["ollama_qwen3_8b", "template"]


def test_no_results_folder_no_writers(tmp_path: Path) -> None:
    assert writers(tmp_path / "missing") == []


# ---------- recheck ----------


def test_an_unchanged_report_rechecks_the_same() -> None:
    c = case()
    assert recheck([saved(c)], {c.name: c}, "template") == []


@pytest.mark.parametrize(
    ("change", "detail"),
    [
        (lambda s: flipped(s, 0), "structure: the three weakest, weakest first"),  # named
        (lambda s: flipped(flipped(s, 0), 1), "first; structure: the two strongest"),  # each
        (lambda s: s[:-1], "checks saved"),  # edge: a check added since
        (lambda s: [*s, s[0]], "checks saved"),  # edge: a check removed since
    ],
)
def test_a_changed_result_is_a_difference(change: Change, detail: str) -> None:
    c = case()
    s = saved(c)
    s = s.model_copy(update={"checks": change(s.checks)})

    [d] = recheck([s], {c.name: c}, "template")

    assert (d.writer, d.case) == ("template", c.name)
    assert detail in d.detail


def test_a_changed_case_is_a_difference() -> None:
    # The same report against a case whose maps have since been played.
    c = case()
    played = case(practice=[practice_map(m.beatmap_id, played=True) for m in c.practice.maps])

    assert recheck([saved(c)], {c.name: played}, "template")


def test_a_gone_case_is_a_difference() -> None:
    c = case()
    assert recheck([saved(c)], {}, "w") == [Difference("w", c.name, "no such case")]


# ---------- The report ----------


@pytest.mark.parametrize(
    ("part", "whole", "text"),
    [
        (9, 10, "9/10 (90%)"),
        (1, 3, "1/3 (33%)"),
        (0, 4, "0/4 (0%)"),
        (0, 0, "0/0"),  # edge: nothing to divide by
    ],
)
def test_pct(part: int, whole: int, text: str) -> None:
    assert pct(part, whole) == text


def test_the_report_with_nothing_saved(tmp_path: Path) -> None:
    text = build_report(tmp_path, tmp_path, [case()], NOW)

    assert text.startswith("# Eval report\n")
    assert "Built 2026-01-02" in text
    assert "**Cases:** 1 players" in text
    assert "## The judge" not in text  # nothing judged: no section
    assert "No hand grades yet" in text
    assert text.endswith("\n") and not text.endswith("\n\n")


def test_the_weakest_skills_are_counted() -> None:
    scores = {"aim": 50.0, "speed": 60.0, "accuracy": 70.0, "consistency": 80.0,
              "stamina": 90.0, "reading": 95.0}  # fmt: skip
    cases = [case(scores=scores), case(scores=scores),
             case(scores={**scores, "reading": 10.0})]  # fmt: skip

    text = build_report(Path("nowhere"), Path("nowhere"), cases, NOW)

    assert "Weakest skills: aim 2, reading 1." in text  # most first


@pytest.fixture
def results(tmp_path: Path) -> Path:
    """Two writers: a template, and a model that fell back once and failed a check once."""
    a, b = case(), case().model_copy(update={"name": "zeta"})
    llm = template_report(facts()).model_copy(update={"source": "llm", "model": "fake:w"})
    fell = template_report(facts()).model_copy(update={"fallback_reason": "numbers: 99"})
    for c in (a, b):
        write_json(report_path("", c.name, tmp_path), saved(c, seconds=0.0))
    write_json(report_path("fake:w", a.name, tmp_path), saved(a, llm, "fake:w", 120.0))
    bad = saved(b, fell, "fake:w", 60.0)
    bad = bad.model_copy(update={"checks": [
        bad.checks[0].model_copy(update={"passed": False, "detail": "no summary"}),
        *bad.checks[1:]]})  # fmt: skip
    write_json(report_path("fake:w", b.name, tmp_path), bad)
    return tmp_path


def test_the_automatic_checks_table(results: Path) -> None:
    text = build_report(results, results / "hand", [case()], NOW)

    assert "| fake_w | 2 | 1/2 (50%) | 1/2 (50%) | 100% | 90 s |" in text
    assert "| template | 2 | 0/2 (0%) | 2/2 (100%) | 100% | 0 s |" in text
    assert "- fake_w / zeta: numbers: 99" in text  # why the words weren't used
    failed = "- fake_w / zeta: structure: the three weakest, weakest first: no summary"
    assert failed in text  # the failed check


def test_the_judge_table_and_lowest_grades(results: Path) -> None:
    for name, scores in [("peppy", (5, 4, 3, 2, 1)), ("zeta", (5, 5, 5, 5, 5))]:
        write_json(judgement_path("fake:w", name, results), judgement(name, scores))
    write_json(judgement_path("", "peppy", results), judgement("peppy", None, "bad answer"))

    text = build_report(results, results / "hand", [case()], NOW)

    assert "| fake_w | fake:judge | 2/2 | 5.00 | 4.50 | 4.00 | 3.50 | 3.00 |" in text
    assert "| template | fake:judge | 0/1 | - | - | - | - | - |" in text  # failed: no means
    low = text.split("Lowest grades, with the judge's reasons:\n\n")[1].split("\n\n")[0]
    lines = low.splitlines()
    assert len(lines) == 8  # at most 8, lowest first
    assert lines[0] == "- fake_w / peppy, specific 1: specific reason"
    assert lines[1] == "- fake_w / peppy, maps 2: maps reason"


def test_the_agreement_table(results: Path) -> None:
    write_json(judgement_path("fake:w", "peppy", results), judgement("peppy", (5, 4, 3, 2, 1)))
    write_json(hand_grade_path("fake:w", "peppy", results / "hand"), hand("peppy", 5, 5, 1, 2, 4))

    text = build_report(results, results / "hand", [case()], NOW)

    assert "No hand grades yet" not in text
    assert "| fake_w | numbers | 1 | 100% | 100% | +0.00 |" in text
    assert "| fake_w | evidence | 1 | 0% | 100% | -1.00 |" in text
    assert "| fake_w | plan | 1 | 0% | 0% | +2.00 |" in text
    assert "| fake_w | specific | 1 | 0% | 0% | -3.00 |" in text


def test_hand_grades_without_judgements_arent_compared(results: Path) -> None:
    write_json(hand_grade_path("fake:w", "peppy", results / "hand"), hand("peppy"))

    assert "No hand grades yet" in build_report(results, results / "hand", [case()], NOW)


# ---------- The commands ----------


@pytest.fixture
def dirs(tmp_path: Path) -> dict[str, Path]:
    d = {"cases": tmp_path / "cases", "results": tmp_path / "results", "hand": tmp_path / "hand"}
    write_case(case(), d["cases"])
    return d


def run(dirs: dict[str, Path], *args: str) -> int:
    return cli.main([*args, "--cases", str(dirs["cases"]), "--results", str(dirs["results"]),
                     "--hand-grades", str(dirs["hand"])])  # fmt: skip


def test_recheck_passes_on_unchanged_reports(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    run(dirs, "report")

    assert run(dirs, "recheck") == 0
    out = capsys.readouterr().out
    assert "template: 1 saved reports re-checked" in out
    assert "all the same as saved" in out


def test_recheck_fails_on_a_changed_result(dirs: dict[str, Path],
                                           capsys: pytest.CaptureFixture[str]) -> None:  # fmt: skip
    run(dirs, "report")
    path = report_path("", "peppy", dirs["results"])
    s = SavedReport.model_validate_json(path.read_text(encoding="utf-8"))
    write_json(path, s.model_copy(update={"checks": flipped(s.checks, 0)}))

    assert run(dirs, "recheck") == 1
    out = capsys.readouterr().out
    assert "template / peppy: structure: the three weakest" in out
    assert "1 changed" in out


def test_recheck_fails_with_nothing_saved(dirs: dict[str, Path]) -> None:
    # Nothing to re-check is a mistake in CI (a wrong folder), not a pass.
    assert run(dirs, "recheck") == 1


def test_summarize_writes_the_report(dirs: dict[str, Path], tmp_path: Path) -> None:
    run(dirs, "report")
    out = tmp_path / "deep" / "REPORT.md"

    assert run(dirs, "summarize", "--out", str(out)) == 0

    raw = out.read_bytes()
    assert raw.startswith(b"# Eval report\n") and b"\r\n" not in raw
    assert b"| template | 1 |" in raw


# ---------- The committed report ----------


def test_the_committed_report_is_up_to_date() -> None:
    # Rebuilt from the committed results on the day it says it was built: any other
    # difference means a result changed without `summarize` being run again.
    if not REPORT_PATH.exists():
        pytest.skip(f"no {REPORT_PATH} (run from the repository root)")
    committed = REPORT_PATH.read_text(encoding="utf-8")
    built = re.search(r"Built (\d{4})-(\d\d)-(\d\d)", committed)
    assert built
    year, month, day = (int(g) for g in built.groups())
    when = datetime(year, month, day, tzinfo=UTC)

    assert build_report(RESULTS_DIR, HAND_GRADES_DIR, read_cases(CASES_DIR), when) == committed
