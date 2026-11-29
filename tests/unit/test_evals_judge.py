"""Unit tests for the eval judge: saved results, the rubric and what the judge is shown,
grading with a (fake) judge model, agreement with hand grades, and the report, judge and
grade commands. Cases are built by hand (tests/unit/test_evals.py's); no model is run.
tests/integration/test_eval_judge_live.py runs a real judge.
"""

import io
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from osu_coach.coach import template_report
from osu_coach.evals import __main__ as cli
from osu_coach.evals.cases import write_case
from osu_coach.evals.judge import (
    CRITERIA,
    RUBRIC,
    Agreement,
    agreement,
    answer_schema,
    facts_text,
    judge,
    judge_prompt,
    mean_scores,
    report_text,
)
from osu_coach.evals.results import (
    Grade,
    HandGrade,
    Judgement,
    SavedReport,
    hand_grade_path,
    judgement_path,
    read_hand_grades,
    read_judgements,
    read_reports,
    report_path,
    write_json,
    writer_slug,
)
from osu_coach.llm import LLMError, Message, Reply, Tool
from tests.unit.test_evals import case, facts, practice_map

REPORT = template_report(facts())


def grades(*scores: int) -> list[Grade]:
    return [
        Grade(criterion=c, score=s, reason=f"{c} reason")
        for c, s in zip(CRITERIA, scores, strict=True)
    ]


def judgement(case_name: str = "peppy", scores: tuple[int, ...] | None = (4, 4, 4, 4, 4),
              error: str | None = None) -> Judgement:  # fmt: skip
    return Judgement(case=case_name, writer="", judge="fake:judge", seconds=1.0,
                     grades=None if scores is None else grades(*scores), error=error)  # fmt: skip


def hand(case_name: str = "peppy", *scores: int) -> HandGrade:
    return HandGrade(case=case_name, writer="", grades=grades(*(scores or (4, 4, 4, 4, 4))))


# ---------- Saved results ----------


@pytest.mark.parametrize(
    ("model", "slug"),
    [
        ("ollama:qwen3:8b", "ollama_qwen3_8b"),
        ("ollama:bonsai-2:9b", "ollama_bonsai_2_9b"),
        ("", "template"),  # no model: template reports
        (":::", "template"),  # edge: nothing usable left
    ],
)
def test_writer_slug(model: str, slug: str) -> None:
    assert writer_slug(model) == slug


def test_results_live_in_one_folder_per_writer(tmp_path: Path) -> None:
    assert (
        report_path("ollama:qwen3:8b", "peppy", tmp_path)
        == tmp_path / "ollama_qwen3_8b" / "peppy.report.json"
    )
    assert judgement_path("", "peppy", tmp_path) == tmp_path / "template" / "peppy.judge.json"
    assert hand_grade_path("", "peppy", tmp_path) == tmp_path / "template" / "peppy.json"


def test_saved_files_are_json_with_lf(tmp_path: Path) -> None:
    path = write_json(tmp_path / "a" / "x.json", judgement())  # folders made as needed

    raw = path.read_bytes()
    assert b"\r\n" not in raw and raw.endswith(b"\n")
    assert json.loads(raw)["judge"] == "fake:judge"


def test_reading_back_in_file_name_order(tmp_path: Path) -> None:
    # Capitals first, as on Linux, whatever the file system lists first.
    for name in ("b", "C", "A"):
        write_json(judgement_path("", name, tmp_path), judgement(name))

    assert [j.case for j in read_judgements("", tmp_path)] == ["A", "C", "b"]


def test_nothing_saved_reads_as_nothing(tmp_path: Path) -> None:
    assert read_reports("ollama:x", tmp_path) == []
    assert read_judgements("", tmp_path) == []
    assert read_hand_grades("", tmp_path) == []


def test_reports_and_hand_grades_read_back(tmp_path: Path) -> None:
    saved = SavedReport(case="peppy", writer="", seconds=0.1, report=REPORT, checks=[])
    write_json(report_path("", "peppy", tmp_path / "r"), saved)
    write_json(hand_grade_path("", "peppy", tmp_path / "h"), hand())

    assert read_reports("", tmp_path / "r") == [saved]
    assert read_hand_grades("", tmp_path / "h") == [hand()]


@pytest.mark.parametrize("score", [0, 6, -1])
def test_grades_are_1_to_5(score: int) -> None:
    with pytest.raises(ValidationError):
        Grade(criterion="numbers", score=score)


# ---------- What the judge is shown ----------


def test_the_rubric() -> None:
    assert CRITERIA == ["numbers", "evidence", "plan", "maps", "specific"]
    assert all(c.question.endswith("?") and c.one and c.five for c in RUBRIC)


def test_the_facts_shown() -> None:
    text = facts_text(case())

    assert text.startswith("Player: peppy\nSkill scores (0-100):\n- Aim: 41\n")
    assert "- Reading: 7.4" in text
    # The maps, with the skill they were picked for and the level they were picked from.
    assert "Practice maps, picked for reading (the player's comfort level: 3.7 stars):" in text
    assert "- AR 9; 4.0★" in text


def test_the_facts_without_maps() -> None:
    assert facts_text(case(practice=[], target=None)).endswith("No practice maps were picked.")


def test_the_report_shown() -> None:
    text = report_text(REPORT)

    assert text.startswith(
        f"Summary: {REPORT.summary}\nWeaknesses (weakest first):\n- Reading (7.4/100). Evidence:"
    )
    assert "    * The highest AR you've passed is 9.0" in text
    assert "Explanation:" not in text  # a template report has none
    assert "Practice plan:\n1. " in text
    # The maps show under the report on the page, so the judge sees them too.
    assert (
        "Practice maps (shown with the report):\n- A - T101 [Insane], 4 stars: AR 9; 4.0★" in text
    )


def test_a_models_explanations_are_shown() -> None:
    weak = [w.model_copy(update={"explanation": f"About {w.skill}."}) for w in REPORT.weaknesses]

    text = report_text(REPORT.model_copy(update={"weaknesses": weak}))

    assert "    Explanation: About reading." in text


def test_a_report_without_maps_shows_none() -> None:
    assert "Practice maps (shown" not in report_text(REPORT.model_copy(update={"maps": []}))


def test_the_prompt_has_the_facts_the_report_and_the_rubric() -> None:
    prompt = judge_prompt(case(), REPORT)

    assert (
        prompt.index("The facts:") < prompt.index("The report:") < prompt.index("Grade the report")
    )
    for c in RUBRIC:
        assert f"- {c.name}: {c.question} 1 = {c.one}. 5 = {c.five}." in prompt


def test_the_answer_schema() -> None:
    items = answer_schema()["properties"]["grades"]
    assert items["minItems"] == items["maxItems"] == 5
    props = items["items"]["properties"]
    assert props["criterion"]["enum"] == CRITERIA
    assert (props["score"]["minimum"], props["score"]["maximum"]) == (1, 5)


# ---------- Grading with a judge ----------


class FakeJudge:
    """Answers with this text, or raises; records what it was asked."""

    name = "fake:judge"

    def __init__(self, answer: str | Exception) -> None:
        self.answer = answer
        self.asked: list[dict[str, Any]] = []

    async def chat(self, messages: list[Message], tools: list[Tool] | None = None,
                   schema: dict[str, Any] | None = None) -> Reply:  # fmt: skip
        self.asked.append({"messages": messages, "tools": tools, "schema": schema})
        if isinstance(self.answer, Exception):
            raise self.answer
        return Reply(self.answer, [], {"role": "assistant", "content": self.answer})


def answer(scores: dict[str, int]) -> str:
    return json.dumps(
        {"grades": [{"criterion": c, "score": s, "reason": "why"} for c, s in scores.items()]}
    )


async def test_a_judgement() -> None:
    # Graded in any order: kept in the rubric's.
    shuffled = {"specific": 5, "maps": 2, "plan": 3, "evidence": 4, "numbers": 1}
    client = FakeJudge(answer(shuffled))

    j = await judge(case(), REPORT, "ollama:qwen3:8b", client)

    assert (j.case, j.writer, j.judge, j.error) == ("peppy", "ollama:qwen3:8b", "fake:judge", None)
    assert [(g.criterion, g.score) for g in j.grades or []] == [
        ("numbers", 1), ("evidence", 4), ("plan", 3), ("maps", 2), ("specific", 5)]  # fmt: skip
    assert j.seconds >= 0


async def test_what_the_judge_is_asked() -> None:
    client = FakeJudge(answer(dict.fromkeys(CRITERIA, 3)))

    await judge(case(), REPORT, "", client)

    [asked] = client.asked
    system, user = asked["messages"]
    assert system["role"] == "system"
    assert "strictly and\nfairly" in system["content"]
    assert user == {"role": "user", "content": judge_prompt(case(), REPORT)}
    assert asked["schema"] == answer_schema()
    assert asked["tools"] is None  # the judge looks nothing up


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (LLMError("down"), "the judge couldn't be reached (down)"),
        ("not json", "the judge's answer wasn't in the expected shape"),
        (
            answer({**dict.fromkeys(CRITERIA, 3), "numbers": 9}),
            "the judge's answer wasn't in the expected shape",
        ),
        (answer({c: 3 for c in CRITERIA if c != "maps"}), "no grade for maps"),
        (json.dumps({"grades": []}), "no grade for numbers, evidence, plan, maps, specific"),
    ],
    ids=["unreachable", "not-json", "score-out-of-range", "one-missing", "none"],
)
async def test_a_failed_judgement_says_why(reply: str | Exception, error: str) -> None:
    j = await judge(case(), REPORT, "", FakeJudge(reply))

    assert (j.grades, j.error) == (None, error)


# ---------- Summaries ----------


def test_mean_scores_leave_out_failed_judgements() -> None:
    judgements = [judgement("a", (2, 4, 4, 4, 4)), judgement("b", (4, 4, 4, 4, 2)),
                  judgement("c", None, "down")]  # fmt: skip

    means = mean_scores(judgements)

    assert means == {"numbers": 3.0, "evidence": 4.0, "plan": 4.0, "maps": 4.0, "specific": 3.0}


def test_no_judgements_no_means() -> None:
    assert mean_scores([]) == {}


def test_agreement() -> None:
    judged = [judgement("a", (5, 4, 3, 2, 1)), judgement("b", (3, 3, 3, 3, 3))]
    by_hand = [hand("a", 5, 3, 1, 2, 2), hand("b", 3, 3, 3, 1, 3)]

    result = {a.criterion: a for a in agreement(judged, by_hand)}

    assert result["numbers"] == Agreement(
        "numbers", 2, exact=1.0, within_one=1.0, mean_difference=0.0
    )
    assert result["evidence"] == Agreement(
        "evidence", 2, exact=0.5, within_one=1.0, mean_difference=0.5
    )
    # Two apart on one report: not within one; the judge kinder by 1 on average.
    assert result["plan"] == Agreement("plan", 2, exact=0.5, within_one=0.5, mean_difference=1.0)
    assert result["specific"].mean_difference == -0.5  # the judge harsher


def test_agreement_only_on_reports_both_graded() -> None:
    judged = [judgement("a"), judgement("b"), judgement("c", None, "down")]

    result = agreement(judged, [hand("b"), hand("c"), hand("z")])

    assert {a.pairs for a in result} == {1}  # only b: c failed, z wasn't judged


def test_a_hand_grade_without_a_criterion_leaves_it_out() -> None:
    # Edge: a hand grade missing a criterion (a file edited by hand, say).
    partial = HandGrade(case="a", writer="", grades=[g for g in grades(4, 4, 4, 4, 4)
                                                     if g.criterion != "maps"])  # fmt: skip

    result = {a.criterion: a.pairs for a in agreement([judgement("a")], [partial])}

    assert "maps" not in result
    assert result == {"numbers": 1, "evidence": 1, "plan": 1, "specific": 1}


def test_no_hand_grades_no_agreement() -> None:
    assert agreement([judgement()], []) == []


# ---------- The commands ----------


@pytest.fixture
def dirs(tmp_path: Path) -> dict[str, Path]:
    d = {"cases": tmp_path / "cases", "results": tmp_path / "results", "hand": tmp_path / "hand"}
    write_case(case(), d["cases"])
    return d


def run(dirs: dict[str, Path], *args: str) -> int:
    return cli.main([*args, "--cases", str(dirs["cases"]), "--results", str(dirs["results"]),
                     "--hand-grades", str(dirs["hand"])])  # fmt: skip


def test_report_saves_each_report_with_its_checks(dirs: dict[str, Path]) -> None:
    assert run(dirs, "report") == 0

    [saved] = read_reports("", dirs["results"])
    assert (saved.case, saved.writer, saved.report.source) == ("peppy", "", "template")
    assert len(saved.checks) == 13 and all(c.passed for c in saved.checks)
    assert any(c.value is not None for c in saved.checks)  # the measurement is kept


def test_report_fails_when_a_check_does(dirs: dict[str, Path]) -> None:
    write_case(case(practice=[practice_map(101, played=True)]), dirs["cases"])

    assert run(dirs, "report") == 1
    assert read_reports("", dirs["results"])  # saved all the same


@pytest.fixture
def fake_judge(monkeypatch: pytest.MonkeyPatch) -> FakeJudge:
    client = FakeJudge(answer({"numbers": 4, "evidence": 3, "plan": 2, "maps": 5, "specific": 1}))
    monkeypatch.setattr(
        cli, "client_from_setting", lambda setting, http, url: client if setting else None
    )
    return client


def test_judge_grades_and_saves(dirs: dict[str, Path], fake_judge: FakeJudge,
                                capsys: pytest.CaptureFixture[str]) -> None:  # fmt: skip
    run(dirs, "report")

    assert run(dirs, "judge", "--judge", "fake:judge") == 0

    [j] = read_judgements("", dirs["results"])
    assert [g.score for g in j.grades or []] == [4, 3, 2, 5, 1]
    out = capsys.readouterr().out
    assert "1 reports graded by fake:judge" in out
    assert "numbers    mean 4.00 / 5" in out
    assert "lowest grades:\n  peppy specific 1: why" in out


def test_judge_needs_saved_reports(dirs: dict[str, Path], fake_judge: FakeJudge) -> None:
    assert run(dirs, "judge", "--judge", "fake:judge") == 1


def test_judge_needs_a_model(dirs: dict[str, Path], fake_judge: FakeJudge) -> None:
    run(dirs, "report")

    assert run(dirs, "judge", "--judge", "") == 1


def test_judge_says_why_a_report_wasnt_graded(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run(dirs, "report")
    client = FakeJudge(LLMError("down"))
    monkeypatch.setattr(cli, "client_from_setting", lambda setting, http, url: client)

    run(dirs, "judge", "--judge", "fake:judge")

    assert "peppy: not graded: the judge couldn't be reached (down)" in capsys.readouterr().out


def answers(*replies: str) -> Any:
    it = iter(replies)
    return lambda prompt: next(it)


def grade(dirs: dict[str, Path], *replies: str) -> int:
    return cli.grade_by_hand(
        "", dirs["cases"], dirs["results"], dirs["hand"], None, answers(*replies)
    )


def test_grading_by_hand(dirs: dict[str, Path]) -> None:
    run(dirs, "report")

    # A 9 isn't a grade: asked again.
    assert grade(dirs, "4", "9", "3", "5", "2", "1", "too generic") == 0

    [h] = read_hand_grades("", dirs["hand"])
    assert [(g.criterion, g.score) for g in h.grades] == [
        ("numbers", 4), ("evidence", 3), ("plan", 5), ("maps", 2), ("specific", 1)]  # fmt: skip
    assert h.note == "too generic"


def test_q_stops_without_saving_a_half_graded_report(dirs: dict[str, Path]) -> None:
    run(dirs, "report")

    assert grade(dirs, "4", "3", "q") == 0

    assert read_hand_grades("", dirs["hand"]) == []


def test_a_graded_report_isnt_asked_again(dirs: dict[str, Path]) -> None:
    run(dirs, "report")
    grade(dirs, "4", "4", "4", "4", "4", "")

    # No more answers: it would fail if it asked for any.
    assert grade(dirs) == 0


def test_grading_shows_the_agreement(dirs: dict[str, Path], fake_judge: FakeJudge,
                                     capsys: pytest.CaptureFixture[str]) -> None:  # fmt: skip
    run(dirs, "report")
    run(dirs, "judge", "--judge", "fake:judge")  # 4 3 2 5 1

    grade(dirs, "4", "3", "4", "5", "2", "")

    out = capsys.readouterr().out
    assert "agreement with hand grades:" in out
    assert "plan       1 reports: 0% the same, 0% within 1, judge -2.00 on average" in out
    assert "numbers    1 reports: 100% the same, 100% within 1, judge +0.00 on average" in out


def test_grading_needs_saved_reports(dirs: dict[str, Path]) -> None:
    assert grade(dirs) == 1


def test_output_is_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    # "★" can't go through Windows's piped codepage: the commands write UTF-8 instead.
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr("sys.stdout", stream)

    cli.utf8_output()
    print("4.3★", end="")
    stream.flush()

    assert raw.getvalue().decode("utf-8") == "4.3★"
