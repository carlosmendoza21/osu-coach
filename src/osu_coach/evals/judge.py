"""The LLM judge: grades a report's words on a rubric, 1 to 5 per criterion.

The automatic checks (checks.py) catch made-up numbers and wrong structure. They can't
tell whether real numbers are used sensibly ("AR 6.7, below your comfort level of 3.7"
compares an approach rate with a star rating, and passes every check). A judge reads
the report against the facts, as a careful coach would, and grades it.

A judge model is only as good as its agreement with a person, so hand grades on the same
rubric (results.HandGrade) are compared with it: `agreement`.
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from osu_coach.coach import SKILL_NAMES, Report
from osu_coach.evals.cases import Case
from osu_coach.evals.results import Grade, HandGrade, Judgement
from osu_coach.llm import LLMClient, LLMError


@dataclass(frozen=True)
class Criterion:
    name: str
    question: str
    one: str  # what a 1 looks like
    five: str  # what a 5 looks like


RUBRIC = [
    Criterion(
        "numbers",
        "Are the numbers used correctly?",
        "numbers are compared or described wrongly (an AR against a star rating, a share "
        "called a count, a number attached to the wrong skill)",
        "every number is used for what it measures, in the right unit and comparison",
    ),
    Criterion(
        "evidence",
        "Does each weakness's explanation follow from its evidence?",
        "the explanations ignore or contradict the evidence",
        "each explanation says what its evidence shows, and nothing it doesn't",
    ),
    Criterion(
        "plan",
        "Does each plan step train the weakness it's for?",
        "steps are generic or train something else",
        "each step is a concrete way to practise its own weakness",
    ),
    Criterion(
        "maps",
        "Are the practice maps used for the skill they were picked for?",
        "the maps are offered for other skills, or described wrongly",
        "the maps are offered only for their skill, and described as picked",
    ),
    Criterion(
        "specific",
        "Is the report about this player, rather than generic advice?",
        "it could be about anyone",
        "it is clearly about this player's numbers and plays",
    ),
]
CRITERIA = [c.name for c in RUBRIC]

SYSTEM = """You grade coaching reports for osu! (the rhythm game) players, strictly and
fairly, against the facts you're given. You're checking the report's words, not the
facts themselves (those are correct). Grade each criterion from 1 (bad) to 5 (good),
with one short sentence saying why. Penalise mistakes you can point to; don't reward
length."""


class JudgeAnswer(BaseModel):
    grades: list[Grade]


def answer_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "grades": {
                "type": "array",
                "minItems": len(RUBRIC),
                "maxItems": len(RUBRIC),
                "items": {
                    "type": "object",
                    "properties": {
                        "criterion": {"type": "string", "enum": CRITERIA},
                        "score": {"type": "integer", "minimum": 1, "maximum": 5},
                        "reason": {"type": "string"},
                    },
                    "required": ["criterion", "score", "reason"],
                },
            }
        },
        "required": ["grades"],
    }


def facts_text(case: Case) -> str:
    """The facts the report was written from, as a grader needs them."""
    f, p = case.facts, case.practice
    lines = [f"Player: {f.username}", "Skill scores (0-100):"]
    lines += [f"- {SKILL_NAMES[s]}: {v:g}" for s, v in f.scores.items()]
    if p.target_skill and p.maps:
        lines.append(
            f"Practice maps, picked for {SKILL_NAMES[p.target_skill].lower()} "
            f"(the player's comfort level: {p.comfort_stars:g} stars):"
        )
        lines += [f"- {m.reason}" for m in p.maps]
    else:
        lines.append("No practice maps were picked.")
    return "\n".join(lines)


def report_text(report: Report) -> str:
    """The report as the player would read it: the evidence code wrote, and the words."""
    lines = [f"Summary: {report.summary}", "Weaknesses (weakest first):"]
    for w in report.weaknesses:
        lines.append(f"- {SKILL_NAMES[w.skill]} ({w.score:g}/100). Evidence:")
        lines += [f"    * {e}" for e in w.evidence]
        if w.explanation:
            lines.append(f"    Explanation: {w.explanation}")
    lines.append("Practice plan:")
    lines += [f"{i}. {p.text}" for i, p in enumerate(report.plan, 1)]
    # The maps show under the report on the page, so they're part of what's graded.
    if report.maps:
        lines.append("Practice maps (shown with the report):")
        lines += [f"- {m.name}, {m.star_rating:g} stars: {m.reason}" for m in report.maps]
    return "\n".join(lines)


def judge_prompt(case: Case, report: Report) -> str:
    rubric = "\n".join(f"- {c.name}: {c.question} 1 = {c.one}. 5 = {c.five}." for c in RUBRIC)
    return (
        f"The facts:\n{facts_text(case)}\n\nThe report:\n{report_text(report)}\n\n"
        f"Grade the report on each criterion:\n{rubric}\n\n"
        "Answer as JSON: one grade for each criterion."
    )


async def judge(case: Case, report: Report, writer: str, client: LLMClient) -> Judgement:
    """The judge's grades for one report, or the reason it couldn't grade it."""
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": judge_prompt(case, report)},
    ]
    started = time.monotonic()
    grades: list[Grade] | None = None
    error: str | None = None
    try:
        reply = await client.chat(messages, schema=answer_schema())
        answer = JudgeAnswer.model_validate_json(reply.text)
        named = {g.criterion: g for g in answer.grades}
        missing = [c for c in CRITERIA if c not in named]
        if missing:
            error = f"no grade for {', '.join(missing)}"
        else:
            grades = [named[c] for c in CRITERIA]
    except LLMError as e:
        error = f"the judge couldn't be reached ({e})"
    except ValidationError:
        error = "the judge's answer wasn't in the expected shape"
    return Judgement(
        case=case.name,
        writer=writer,
        judge=client.name,
        seconds=round(time.monotonic() - started, 1),
        grades=grades,
        error=error,
    )


# ---------- Summaries ----------


def mean_scores(judgements: Sequence[Judgement]) -> dict[str, float]:
    """Each criterion's mean score over the reports the judge graded."""
    graded = [j for j in judgements if j.grades]
    out: dict[str, float] = {}
    for c in CRITERIA:
        scores = [g.score for j in graded for g in j.grades or [] if g.criterion == c]
        if scores:
            out[c] = sum(scores) / len(scores)
    return out


@dataclass(frozen=True)
class Agreement:
    criterion: str
    pairs: int  # reports both a person and the judge graded
    exact: float  # share with the same score
    within_one: float  # share no more than 1 apart
    mean_difference: float  # judge minus person, on average: > 0 means the judge is kinder


def agreement(judgements: Sequence[Judgement], hand: Sequence[HandGrade]) -> list[Agreement]:
    """How the judge's grades compare with a person's, per criterion, on the reports
    both graded."""
    by_case = {h.case: {g.criterion: g.score for g in h.grades} for h in hand}
    out: list[Agreement] = []
    for c in CRITERIA:
        pairs = [
            (g.score, by_case[j.case][c])
            for j in judgements
            if j.grades and j.case in by_case and c in by_case[j.case]
            for g in j.grades
            if g.criterion == c
        ]
        if not pairs:
            continue
        n = len(pairs)
        out.append(
            Agreement(
                criterion=c,
                pairs=n,
                exact=sum(a == b for a, b in pairs) / n,
                within_one=sum(abs(a - b) <= 1 for a, b in pairs) / n,
                mean_difference=sum(a - b for a, b in pairs) / n,
            )
        )
    return out
