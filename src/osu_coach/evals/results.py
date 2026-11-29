"""Saved eval results: reports, the judge's grades, and grades given by hand.

A report from a local model takes minutes, so it's written once and saved; it can then
be checked, judged and graded by hand later, and re-checked in CI without a model.

  evals/results/<writer>/<case>.report.json    a report, its checks, how long it took
  evals/results/<writer>/<case>.judge.json     a judge's grades for that report
  evals/hand_grades/<writer>/<case>.json       a person's grades for it

<writer> is the model that wrote the report's words ("ollama_qwen3_8b"), or "template".
"""

import re
from pathlib import Path

from pydantic import BaseModel, Field

from osu_coach.coach import Report

RESULTS_DIR = Path("evals/results")
HAND_GRADES_DIR = Path("evals/hand_grades")


def writer_slug(model: str) -> str:
    """A folder name for a report writer: "ollama:qwen3:8b" -> "ollama_qwen3_8b";
    no model -> "template"."""
    return re.sub(r"[^A-Za-z0-9]+", "_", model).strip("_") or "template"


class SavedCheck(BaseModel):
    name: str
    passed: bool
    detail: str = ""
    value: float | None = None


class SavedReport(BaseModel):
    case: str
    writer: str  # the model asked to write it ("" for templates)
    seconds: float
    report: Report
    checks: list[SavedCheck]


class Grade(BaseModel):
    criterion: str
    score: int = Field(ge=1, le=5)
    reason: str = ""


class Judgement(BaseModel):
    case: str
    writer: str
    judge: str  # the model that graded it
    seconds: float
    grades: list[Grade] | None  # None: the judge failed (see error)
    error: str | None = None


class HandGrade(BaseModel):
    case: str
    writer: str
    grades: list[Grade]
    note: str = ""


def write_json(path: Path, model: BaseModel) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # "\n" on every system: Windows would otherwise write "\r\n".
    path.write_text(model.model_dump_json(indent=1) + "\n", encoding="utf-8", newline="\n")
    return path


def report_path(writer: str, case: str, root: Path = RESULTS_DIR) -> Path:
    return root / writer_slug(writer) / f"{case}.report.json"


def judgement_path(writer: str, case: str, root: Path = RESULTS_DIR) -> Path:
    return root / writer_slug(writer) / f"{case}.judge.json"


def hand_grade_path(writer: str, case: str, root: Path = HAND_GRADES_DIR) -> Path:
    return root / writer_slug(writer) / f"{case}.json"


def read_all[T: BaseModel](folder: Path, pattern: str, model: type[T]) -> list[T]:
    """Every file matching in the folder, by file name (the same order on any system).
    A folder that doesn't exist has none."""
    files = sorted(folder.glob(pattern), key=lambda p: p.name)
    return [model.model_validate_json(p.read_text(encoding="utf-8")) for p in files]


def read_reports(writer: str, root: Path = RESULTS_DIR) -> list[SavedReport]:
    return read_all(root / writer_slug(writer), "*.report.json", SavedReport)


def read_judgements(writer: str, root: Path = RESULTS_DIR) -> list[Judgement]:
    return read_all(root / writer_slug(writer), "*.judge.json", Judgement)


def read_hand_grades(writer: str, root: Path = HAND_GRADES_DIR) -> list[HandGrade]:
    return read_all(root / writer_slug(writer), "*.json", HandGrade)
