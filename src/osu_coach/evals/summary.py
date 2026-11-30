"""The eval report (evals/REPORT.md), and re-checking saved reports.

Everything here reads saved results only: no database, no model. So CI can re-check the
saved model outputs, and the report can be rebuilt any time from what's committed.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean

from osu_coach.evals.cases import Case
from osu_coach.evals.checks import check_case
from osu_coach.evals.judge import CRITERIA, agreement, mean_scores
from osu_coach.evals.results import (
    HandGrade,
    Judgement,
    SavedCheck,
    SavedReport,
    read_hand_grades,
    read_judgements,
    read_reports,
)

REPORT_PATH = Path("evals/REPORT.md")


def writers(results: Path) -> list[str]:
    """The writer folders with saved reports, by name ("ollama_qwen3_8b", "template")."""
    if not results.is_dir():
        return []
    return sorted(p.name for p in results.iterdir() if p.is_dir() and any(p.glob("*.report.json")))


# ---------- Re-checking ----------


@dataclass(frozen=True)
class Difference:
    writer: str
    case: str
    detail: str


def recheck(saved: Sequence[SavedReport], cases: dict[str, Case], writer: str) -> list[Difference]:
    """Run the checks again on saved reports; where a result differs from the saved one
    (or the case is gone), say so. The checks are deterministic, so a difference means
    a check, a case or a saved file changed."""
    out: list[Difference] = []
    for s in saved:
        if s.case not in cases:
            out.append(Difference(writer, s.case, "no such case"))
            continue
        now = [SavedCheck(name=c.name, passed=c.passed, detail=c.detail, value=c.value)
               for c in check_case(cases[s.case], s.report).checks]  # fmt: skip
        if now != s.checks:
            changed = [c.name for c, was in zip(now, s.checks, strict=False) if c != was]
            if len(now) != len(s.checks):
                changed.append(f"{len(s.checks)} checks saved, {len(now)} now")
            out.append(Difference(writer, s.case, "; ".join(changed)))
    return out


# ---------- The report ----------


def pct(part: int, whole: int) -> str:
    return f"{part}/{whole} ({part / whole:.0%})" if whole else "0/0"


def writer_rows(slug: str, saved: Sequence[SavedReport]) -> list[str]:
    n = len(saved)
    words = sum(s.report.source == "llm" for s in saved)
    passed = sum(all(c.passed for c in s.checks) for s in saved)
    first = [c.value for s in saved for c in s.checks if c.value is not None]
    seconds = mean(s.seconds for s in saved) if saved else 0.0
    first_text = f"{mean(first):.0%}" if first else "-"
    return [
        f"| {slug} | {n} | {pct(words, n)} | {pct(passed, n)} | {first_text} | {seconds:.0f} s |"
    ]


def judge_rows(slug: str, judgements: Sequence[Judgement]) -> list[str]:
    means = mean_scores(judgements)
    failed = sum(j.grades is None for j in judgements)
    cells = " | ".join(f"{means[c]:.2f}" if c in means else "-" for c in CRITERIA)
    judge = judgements[0].judge if judgements else "-"
    return [f"| {slug} | {judge} | {len(judgements) - failed}/{len(judgements)} | {cells} |"]


def build_report(
    results: Path, hand_root: Path, cases: Sequence[Case], now: datetime | None = None
) -> str:
    """evals/REPORT.md's text, from the saved results."""
    when = (now or datetime.now(UTC)).strftime("%Y-%m-%d")
    slugs = writers(results)
    saved = {w: read_reports(w, results) for w in slugs}
    judged = {w: read_judgements(w, results) for w in slugs}
    hand: dict[str, list[HandGrade]] = {w: read_hand_grades(w, hand_root) for w in slugs}
    weakest: dict[str, int] = {}
    for c in cases:
        skill = min(c.facts.scores, key=lambda s: c.facts.scores[s])
        weakest[skill] = weakest.get(skill, 0) + 1

    lines = [
        "# Eval report",
        "",
        f"Built {when} from the saved results in `evals/results/` and `evals/hand_grades/` by",
        "`uv run python -m osu_coach.evals summarize`. How the evals work: README, Evals.",
        "",
        f"**Cases:** {len(cases)} players (`evals/cases/`). Weakest skills: "
        + ", ".join(f"{s} {n}" for s, n in sorted(weakest.items(), key=lambda t: -t[1]))
        + ".",
        "",
        "## Automatic checks",
        "",
        "Structure, numbers (every number in a model's words is a fact) and practice maps.",
        "",
        "| Writer | Reports | Model's words used | Every check passed | Maps in first range "
        "| Time per report |",
        "|---|---|---|---|---|---|",
    ]  # fmt: skip
    for w in slugs:
        lines += writer_rows(w, saved[w])
    fallbacks = [(w, s.case, s.report.fallback_reason) for w in slugs for s in saved[w]
                 if s.report.fallback_reason]  # fmt: skip
    if fallbacks:
        lines += ["", "Why a model's words weren't used:", ""]
        lines += [f"- {w} / {case}: {reason}" for w, case, reason in fallbacks]
    failing = [(w, s.case, c) for w in slugs for s in saved[w] for c in s.checks if not c.passed]
    if failing:
        lines += ["", "Failed checks:", ""]
        lines += [f"- {w} / {case}: {c.name}: {c.detail}" for w, case, c in failing]

    if any(judged.values()):
        lines += [
            "",
            "## The judge",
            "",
            "Mean grade, 1 to 5, per criterion (see the rubric in `src/osu_coach/evals/judge.py`).",
            "",
            "| Writer | Judge | Graded | " + " | ".join(CRITERIA) + " |",
            "|---|---|---|" + "---|" * len(CRITERIA),
        ]
        for w in slugs:
            if judged[w]:
                lines += judge_rows(w, judged[w])
        graded = [(g.score, w, j.case, g) for w in slugs for j in judged[w] for g in j.grades or []]
        low = sorted(graded, key=lambda t: t[0])[:8]
        if low:
            lines += ["", "Lowest grades, with the judge's reasons:", ""]
            lines += [
                f"- {w} / {case}, {g.criterion} {g.score}: {g.reason}" for _, w, case, g in low
            ]

    agreed = {w: agreement(judged[w], hand[w]) for w in slugs if hand[w] and judged[w]}
    lines += ["", "## How far to trust the judge", ""]
    if agreed:
        lines += [
            "The judge's grades against a person's, on the reports both graded.",
            "",
            "| Writer | Criterion | Reports | Same grade | Within 1 | Judge vs person |",
            "|---|---|---|---|---|---|",
        ]
        for w, rows in agreed.items():
            lines += [f"| {w} | {a.criterion} | {a.pairs} | {a.exact:.0%} | {a.within_one:.0%} | "
                      f"{a.mean_difference:+.2f} |" for a in rows]  # fmt: skip
    else:
        lines.append("No hand grades yet: `uv run python -m osu_coach.evals grade --writer ...`.")
    return "\n".join(lines) + "\n"
