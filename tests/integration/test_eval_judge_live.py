"""Integration tests: a real judge model, served by a local Ollama, grades a report.

Run with:  uv run pytest -m integration tests/integration/test_eval_judge_live.py
Needs:     Ollama running (https://ollama.com) with the judge pulled: `ollama pull
           bonsai-2:9b`, or another named by OLLAMA_JUDGE_MODEL. Skips with the reason
           otherwise (as in CI, which has no model). Slow on a CPU: a few minutes.
The case is built by hand, so no database is needed. A judge's grades can't be checked
for being right (that's what hand grades are for); these check what must hold for any
judge: a grade from 1 to 5 for every criterion, with a reason, or why it couldn't grade.
"""

import os
from collections.abc import AsyncIterator

import httpx
import pytest

from osu_coach.coach import template_report
from osu_coach.config import get_settings
from osu_coach.evals.judge import CRITERIA, judge
from osu_coach.llm import OllamaClient
from tests.unit.test_evals import case, facts

pytestmark = pytest.mark.integration

MODEL = os.environ.get("OLLAMA_JUDGE_MODEL", "bonsai-2:9b")
TIMEOUT_S = 900


@pytest.fixture
async def ollama() -> AsyncIterator[OllamaClient]:
    url = get_settings().ollama_url
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as http:
        try:
            tags = (await http.get(f"{url}/api/tags", timeout=3)).json()
        except httpx.HTTPError:
            pytest.skip(f"Ollama isn't running at {url}. Start it, or install it from ollama.com")
        names = {m["name"] for m in tags.get("models", [])}
        if MODEL not in names and f"{MODEL}:latest" not in names:
            pytest.skip(f"Model {MODEL} isn't pulled. Run: ollama pull {MODEL}")
        yield OllamaClient(http, url, MODEL)


async def test_a_real_judge_grades_a_report(ollama: OllamaClient) -> None:
    j = await judge(case(), template_report(facts()), "", ollama)

    assert (j.case, j.writer, j.judge) == ("peppy", "", f"ollama:{MODEL}")
    if j.grades is None:
        # The judge couldn't grade it: it must say why.
        assert j.error
        pytest.xfail(f"{MODEL} couldn't grade the report: {j.error}")
    assert [g.criterion for g in j.grades] == CRITERIA  # every criterion, in order
    assert all(1 <= g.score <= 5 and g.reason for g in j.grades)
    assert j.error is None
