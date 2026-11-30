# Eval report

Built 2026-11-30 from the saved results in `evals/results/` and `evals/hand_grades/` by
`uv run python -m osu_coach.evals summarize`. How the evals work: README, Evals.

**Cases:** 26 players (`evals/cases/`). Weakest skills: consistency 17, stamina 8, reading 1.

## Automatic checks

Structure, numbers (every number in a model's words is a fact) and practice maps.

| Writer | Reports | Model's words used | Every check passed | Maps in first range | Time per report |
|---|---|---|---|---|---|
| ollama_qwen3_8b | 10 | 9/10 (90%) | 10/10 (100%) | 33% | 122 s |
| template | 26 | 0/26 (0%) | 26/26 (100%) | 33% | 0 s |

Why a model's words weren't used:

- ollama_qwen3_8b / Mathi: numbers not in the facts: 90, 10.5, 90

## The judge

Mean grade, 1 to 5, per criterion (see the rubric in `src/osu_coach/evals/judge.py`).

| Writer | Judge | Graded | numbers | evidence | plan | maps | specific |
|---|---|---|---|---|---|---|---|
| ollama_qwen3_8b | ollama:bonsai-2:9b | 10/10 | 3.50 | 2.80 | 2.90 | 4.60 | 4.70 |
| template | ollama:bonsai-2:9b | 9/10 | 4.44 | 3.44 | 3.67 | 5.00 | 5.00 |

Lowest grades, with the judge's reasons:

- ollama_qwen3_8b / -Rogue-, evidence 1: The explanations for Stamina, Speed, and Reading do not follow from the evidence provided; they misinterpret missing data points.
- ollama_qwen3_8b / CSME, evidence 1: Explanations contradict the evidence; e.g., claiming a clear 271-note run with low misses is 'below average' for stamina contradicts high consistency.
- ollama_qwen3_8b / CSME, plan 1: Steps are generic and misaligned; instructing to practice '271 notes' ignores the actual weakness (speed/aim, not total note count).
- ollama_qwen3_8b / Ivaxa, numbers 1: The report claims the player holds 67% of a map's combo on average while listing '3.4 misses per play' without clarifying this applies to that specific percentage, creating a contradiction regarding accuracy/consistency units.
- ollama_qwen3_8b / Ivaxa, plan 1: Steps are generic and repeat the same evidence rather than offering concrete, varied training methods to address the specific consistency issue.
- ollama_qwen3_8b / Rafis, evidence 1: Explanations for all weaknesses contradict or directly ignore the provided evidence text.
- template / Mathi, numbers 1: Misidentifies Consistency score as 84 instead of 83.6 and incorrectly links stamina (99.6) to a description of 'long streams' which doesn't quantify the actual stamina data provided.
- template / Rafis, evidence 1: The explanation for Consistency claims 34 of 50 plays have no misses, but the text states he holds 87% of a combo with 1.0 misses per play (implying misses exist on most plays).

## How far to trust the judge

The judge's grades against a person's, on the reports both graded.

| Writer | Criterion | Reports | Same grade | Within 1 | Judge vs person |
|---|---|---|---|---|---|
| ollama_qwen3_8b | numbers | 5 | 0% | 60% | -0.80 |
| ollama_qwen3_8b | evidence | 5 | 0% | 40% | -0.40 |
| ollama_qwen3_8b | plan | 5 | 60% | 60% | -1.40 |
| ollama_qwen3_8b | maps | 5 | 20% | 80% | +0.60 |
| ollama_qwen3_8b | specific | 5 | 0% | 60% | +0.40 |
