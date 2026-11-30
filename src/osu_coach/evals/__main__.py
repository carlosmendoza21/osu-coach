"""Run the evals from the command line.

  python -m osu_coach.evals export --all        save every scored player as a case
  python -m osu_coach.evals export 2 7562902    ...or these players
  python -m osu_coach.evals check               write template reports and check them
  python -m osu_coach.evals report --model ollama:qwen3:8b --limit 5
                                  write a model's reports, check them, and save them
  python -m osu_coach.evals judge --writer ollama:qwen3:8b --judge ollama:bonsai-2:9b
                                  grade saved reports with a judge model, and save that
  python -m osu_coach.evals grade --writer ollama:qwen3:8b --limit 5
                                  grade saved reports by hand (it asks for each score)
  python -m osu_coach.evals recheck   run the checks again on every saved report (CI)
  python -m osu_coach.evals summarize write evals/REPORT.md from the saved results

`export` reads the database; the rest read only the saved cases (evals/cases/) and
results (evals/results/, evals/hand_grades/). `check` and `report` exit with 1 if any
check fails, and `recheck` if a saved result no longer matches, so they can gate CI.
"""

import argparse
import asyncio
import io
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Coroutine, Sequence
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from osu_coach.coach import Report, template_report
from osu_coach.coach_llm import llm_report
from osu_coach.config import get_settings
from osu_coach.evals.cases import CASES_DIR, Case, export_case, load_facts, read_cases, write_case
from osu_coach.evals.checks import CaseResult, check_case
from osu_coach.evals.judge import RUBRIC, agreement, facts_text, judge, mean_scores, report_text
from osu_coach.evals.results import (
    HAND_GRADES_DIR,
    RESULTS_DIR,
    Grade,
    HandGrade,
    SavedCheck,
    SavedReport,
    hand_grade_path,
    judgement_path,
    read_hand_grades,
    read_judgements,
    read_reports,
    report_path,
    write_json,
)
from osu_coach.evals.summary import REPORT_PATH, build_report, recheck, writers
from osu_coach.llm import LLMClient, client_from_setting
from osu_coach.models import SkillProfile

LLM_TIMEOUT_S = 900


async def export(osu_ids: Sequence[int], everyone: bool, directory: Path) -> int:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with async_sessionmaker(engine)() as session:
            if everyone:
                osu_ids = list(await session.scalars(select(SkillProfile.player_id)))
            for osu_id in osu_ids:
                case = await export_case(session, osu_id)
                if case is None:
                    print(f"{osu_id}: not scored yet, skipped")
                    continue
                if not case.facts.plays:
                    print(f"{case.name}: no plays, skipped")
                    continue
                path = write_case(case, directory)
                print(f"{case.name}: {len(case.facts.plays)} plays, "
                      f"{len(case.practice.maps)} maps -> {path}")  # fmt: skip
    finally:
        await engine.dispose()
    return 0


async def write_reports(cases: Sequence[Case], model: str) -> list[tuple[Case, Report, float]]:
    """Each case's report (template, or by the named model) and the seconds it took."""
    out: list[tuple[Case, Report, float]] = []
    async with httpx.AsyncClient(timeout=LLM_TIMEOUT_S) as http:
        settings = get_settings()
        llm: LLMClient | None = client_from_setting(model, http, settings.ollama_url)
        for case in cases:
            facts = load_facts(case.facts)
            started = time.monotonic()
            report = template_report(facts) if llm is None else await llm_report(facts, llm)
            out.append((case, report, time.monotonic() - started))
            if llm is not None:
                print(f"  {case.name}: {report.source} in {out[-1][2]:.0f}s", flush=True)
    return out


def summary(results: Sequence[CaseResult]) -> str:
    """Each check's pass rate over the cases, then the cases that failed something."""
    passed: dict[str, int] = defaultdict(int)
    seen: dict[str, int] = defaultdict(int)
    values: dict[str, list[float]] = defaultdict(list)
    for r in results:
        for c in r.checks:
            seen[c.name] += 1
            passed[c.name] += c.passed
            if c.value is not None:
                values[c.name].append(c.value)
    lines = [f"{'check':<48} passed"]
    for name in seen:
        extra = ""
        if values[name]:
            extra = f"   (mean {sum(values[name]) / len(values[name]):.0%})"
        lines.append(f"{name:<48} {passed[name]}/{seen[name]}{extra}")
    llm = sum(r.source == "llm" for r in results)
    lines.append(f"\nreports with the model's words: {llm}/{len(results)}")
    for r in results:
        if r.fallback_reason:
            lines.append(f"  {r.case}: fell back: {r.fallback_reason}")
    failing = [r for r in results if not r.passed]
    if failing:
        lines.append("\nfailed:")
        for r in failing:
            for c in r.checks:
                if not c.passed:
                    lines.append(f"  {r.case}: {c.name}: {c.detail}")
    return "\n".join(lines)


async def check(model: str, directory: Path, limit: int | None) -> int:
    cases = read_cases(directory)[:limit]
    if not cases:
        print(f"no cases in {directory}: run `export` first")
        return 1
    print(f"{len(cases)} cases, reports by {model or 'templates'}")
    reports = await write_reports(cases, model)
    results = [check_case(case, report) for case, report, _ in reports]
    print(summary(results))
    return 0 if all(r.passed for r in results) else 1


async def report(model: str, directory: Path, results: Path, limit: int | None) -> int:
    """Write each case's report, check it, and save both (results/<writer>/)."""
    cases = read_cases(directory)[:limit]
    if not cases:
        print(f"no cases in {directory}: run `export` first")
        return 1
    print(f"{len(cases)} cases, reports by {model or 'templates'}", flush=True)
    checked: list[CaseResult] = []
    for case, written, seconds in await write_reports(cases, model):
        result = check_case(case, written)
        checked.append(result)
        saved = SavedReport(
            case=case.name,
            writer=model,
            seconds=round(seconds, 1),
            report=written,
            checks=[
                SavedCheck(name=c.name, passed=c.passed, detail=c.detail, value=c.value)
                for c in result.checks
            ],
        )
        write_json(report_path(model, case.name, results), saved)
    print(summary(checked))
    return 0 if all(r.passed for r in checked) else 1


def judge_summary(writer: str, results: Path, hand_root: Path) -> str:
    """The judge's mean grade per criterion, its failures and lowest grades, and its
    agreement with hand grades where there are any."""
    judgements = read_judgements(writer, results)
    if not judgements:
        return "no grades yet"
    lines = [f"{len(judgements)} reports graded by {judgements[0].judge}"]
    for criterion, mean in mean_scores(judgements).items():
        lines.append(f"  {criterion:<10} mean {mean:.2f} / 5")
    for j in judgements:
        if j.error:
            lines.append(f"  {j.case}: not graded: {j.error}")
    graded = [(g.score, j.case, g) for j in judgements for g in j.grades or []]
    low = sorted(graded, key=lambda t: t[0])[:5]
    if low:
        lines.append("lowest grades:")
        lines += [f"  {case} {g.criterion} {g.score}: {g.reason}" for _, case, g in low]
    agreed = agreement(judgements, read_hand_grades(writer, hand_root))
    if agreed:
        lines.append("agreement with hand grades:")
        for a in agreed:
            lines.append(
                f"  {a.criterion:<10} {a.pairs} reports: {a.exact:.0%} the same, "
                f"{a.within_one:.0%} within 1, judge {a.mean_difference:+.2f} on average"
            )
    return "\n".join(lines)


async def judge_reports(
    writer: str,
    judge_model: str,
    directory: Path,
    results: Path,
    hand_root: Path,
    limit: int | None,
) -> int:
    """Grade the saved reports with the judge model, and save the grades."""
    saved = read_reports(writer, results)[:limit]
    if not saved:
        print(f"no saved reports by {writer or 'templates'}: run `report` first")
        return 1
    cases = {c.name: c for c in read_cases(directory)}
    async with httpx.AsyncClient(timeout=LLM_TIMEOUT_S) as http:
        client = client_from_setting(judge_model, http, get_settings().ollama_url)
        if client is None:
            print("judge: name a model, e.g. --judge ollama:bonsai-2:9b")
            return 1
        who = writer or "templates"
        print(f"{len(saved)} reports by {who}, judged by {client.name}", flush=True)
        for s in saved:
            if s.case not in cases:
                print(f"  {s.case}: no such case, skipped")
                continue
            graded = await judge(cases[s.case], s.report, writer, client)
            write_json(judgement_path(writer, s.case, results), graded)
            scores = " ".join(f"{g.criterion} {g.score}" for g in graded.grades or [])
            print(f"  {s.case}: {scores or graded.error} ({graded.seconds:.0f}s)", flush=True)
    print(judge_summary(writer, results, hand_root))
    return 0


def grade_by_hand(
    writer: str,
    directory: Path,
    results: Path,
    hand_root: Path,
    limit: int | None,
    ask: Callable[[str], str] = input,
) -> int:
    """Show each saved report and ask a person for the rubric's grades. Reports already
    graded by hand are skipped; "q" stops (grades given so far are kept)."""
    saved = read_reports(writer, results)[:limit]
    if not saved:
        print(f"no saved reports by {writer or 'templates'}: run `report` first")
        return 1
    cases = {c.name: c for c in read_cases(directory)}
    done = {h.case for h in read_hand_grades(writer, hand_root)}
    for s in saved:
        if s.case in done or s.case not in cases:
            continue
        print("=" * 72)
        print(facts_text(cases[s.case]))
        print("-" * 72)
        print(report_text(s.report))
        print("-" * 72)
        grades: list[Grade] = []
        for c in RUBRIC:
            print(f"{c.question}")
            print(f"  1 = {c.one}")
            print(f"  5 = {c.five}")
            while True:
                answer = ask(f"{c.name} (1-5, q to stop): ").strip().lower()
                if answer == "q":
                    return 0
                if answer in {"1", "2", "3", "4", "5"}:
                    grades.append(Grade(criterion=c.name, score=int(answer)))
                    break
                print("  a number from 1 to 5, or q")
        note = ask("a note (optional): ").strip()
        graded = HandGrade(case=s.case, writer=writer, grades=grades, note=note)
        write_json(hand_grade_path(writer, s.case, hand_root), graded)
        print(f"saved {s.case}")
    print(judge_summary(writer, results, hand_root))
    return 0


def recheck_saved(directory: Path, results: Path) -> int:
    """Run the checks again on every saved report: 1 if any result has changed."""
    cases = {c.name: c for c in read_cases(directory)}
    slugs = writers(results)
    if not slugs:
        print(f"no saved reports in {results}")
        return 1
    differences = []
    for w in slugs:
        saved = read_reports(w, results)
        differences += recheck(saved, cases, w)
        print(f"{w}: {len(saved)} saved reports re-checked")
    for d in differences:
        print(f"  {d.writer} / {d.case}: {d.detail}")
    print("all the same as saved" if not differences else f"{len(differences)} changed")
    return 1 if differences else 0


def summarize(directory: Path, results: Path, hand_root: Path, out: Path) -> int:
    """Write the eval report from the saved results."""
    text = build_report(results, hand_root, read_cases(directory))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {out}")
    return 0


def utf8_output() -> None:
    """Print as UTF-8, replacing what can't be shown: reports have "★", and Windows sends
    piped output through a codepage that has no such character (printing it would crash)."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: Sequence[str] | None = None) -> int:
    utf8_output()
    parser = argparse.ArgumentParser(prog="python -m osu_coach.evals")
    sub = parser.add_subparsers(dest="command", required=True)
    exp = sub.add_parser("export", help="save players from the database as eval cases")
    exp.add_argument("osu_ids", nargs="*", type=int)
    exp.add_argument("--all", action="store_true", help="every scored player")
    exp.add_argument("--cases", type=Path, default=CASES_DIR)
    chk = sub.add_parser("check", help="write each case's report and run the checks")
    chk.add_argument("--model", default="", help='e.g. "ollama:qwen3:8b"; empty: templates')
    chk.add_argument("--cases", type=Path, default=CASES_DIR)
    chk.add_argument("--limit", type=int, default=None, help="only the first N cases")
    rpt = sub.add_parser("report", help="write each case's report, check it, and save both")
    rpt.add_argument("--model", default="", help='e.g. "ollama:qwen3:8b"; empty: templates')
    jdg = sub.add_parser("judge", help="grade saved reports with a judge model")
    jdg.add_argument("--judge", required=True, help='e.g. "ollama:bonsai-2:9b"')
    grd = sub.add_parser("grade", help="grade saved reports by hand")
    for p in (jdg, grd):
        p.add_argument("--writer", default="", help="whose saved reports; empty: templates")
    rck = sub.add_parser("recheck", help="run the checks again on every saved report")
    smz = sub.add_parser("summarize", help="write evals/REPORT.md from the saved results")
    smz.add_argument("--out", type=Path, default=REPORT_PATH)
    for p in (rpt, jdg, grd, rck, smz):
        p.add_argument("--cases", type=Path, default=CASES_DIR)
        p.add_argument("--results", type=Path, default=RESULTS_DIR)
        p.add_argument("--hand-grades", type=Path, default=HAND_GRADES_DIR)
        p.add_argument("--limit", type=int, default=None, help="only the first N")
    args = parser.parse_args(argv)

    if args.command == "grade":
        return grade_by_hand(args.writer, args.cases, args.results, args.hand_grades, args.limit)
    if args.command == "recheck":
        return recheck_saved(args.cases, args.results)
    if args.command == "summarize":
        return summarize(args.cases, args.results, args.hand_grades, args.out)
    run: Coroutine[Any, Any, int]
    if args.command == "export":
        if not args.osu_ids and not args.all:
            parser.error("export: give osu! ids, or --all")
        run = export(args.osu_ids, args.all, args.cases)
    elif args.command == "check":
        run = check(args.model, args.cases, args.limit)
    elif args.command == "report":
        run = report(args.model, args.cases, args.results, args.limit)
    else:
        run = judge_reports(
            args.writer, args.judge, args.cases, args.results, args.hand_grades, args.limit
        )
    return asyncio.run(run, loop_factory=asyncio.SelectorEventLoop)


if __name__ == "__main__":
    sys.exit(main())
