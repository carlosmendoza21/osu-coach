"""Train and measure a player's miss model on their analyzed replays.

  python -m osu_coach.miss                 who has analyzed replays, and how many
  python -m osu_coach.miss kingred139      write evals/MISS_MODEL.md: how well it predicts
                                           on maps it hasn't seen, and what it looks at;
                                           and keep that for the coach (miss_models)

Reads the database (docker compose up -d postgres redis); a map's file is downloaded from
osu! if it isn't in data/beatmaps yet. The models are in the dev dependencies only: the
app itself doesn't need them.
"""

import argparse
import asyncio
import math
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx
import numpy as np
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from osu_coach.config import get_settings
from osu_coach.miss.data import ReplayCount, load_dataset, players, save_model
from osu_coach.miss.explain import Effect, explain
from osu_coach.miss.model import Dataset, Result, evaluate
from osu_coach.miss.reasons import MissModel, SavedEffect, SavedRange
from osu_coach.miss.report import build_report
from osu_coach.osu.files import BeatmapFiles
from osu_coach.osu.ratelimiter import RateLimiter

REPORT_PATH = Path("evals/MISS_MODEL.md")
MIN_MAPS = 5  # fewer maps than this can't say how it does on maps it hasn't seen


async def read(player: str | None) -> tuple[list[ReplayCount], Dataset | None]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url)
    redis: Redis = Redis.from_url(settings.redis_url)
    try:
        async with (
            httpx.AsyncClient(timeout=20) as http,
            async_sessionmaker(engine)() as session,
        ):
            if player is None:
                return await players(session), None
            files = BeatmapFiles(http, RateLimiter(redis), settings.data_dir / "beatmaps")
            return [], await load_dataset(session, files, player)
    finally:
        await redis.aclose()
        await engine.dispose()


def saved_model(data: Dataset, missed: Result, effects: list[Effect]) -> MissModel:
    """What the app keeps: the model's held-out score for missed notes, and the effects."""
    best = missed.scores[-1]
    assert best.auc is not None and best.low is not None and best.high is not None

    def saved_range(low: float, high: float, notes: int, odds: float, rate: float) -> SavedRange:
        known = not math.isnan(low)
        return SavedRange(low=low if known else None, high=high if known else None,
                          notes=notes, odds=odds, rate=rate)  # fmt: skip

    return MissModel(
        replays=data.replays, maps=len(np.unique(data.maps)), notes=missed.notes,
        missed=missed.count, auc=best.auc, auc_low=best.low, auc_high=best.high,
        effects=[
            SavedEffect(feature=e.feature, importance=e.importance, steady=e.steady,
                        models=e.models,
                        ranges=[saved_range(r.low, r.high, r.notes, r.odds, r.rate)
                                for r in e.ranges])
            for e in effects
        ],
    )  # fmt: skip


async def save(player: str, model: MissModel) -> int | None:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with async_sessionmaker(engine)() as session:
            return await save_model(session, player, model)
    finally:
        await engine.dispose()


def problem(player: str, data: Dataset) -> str | None:
    """Why these replays can't be used, if they can't."""
    if data.replays == 0:
        return f"no analyzed replays by {player}"
    if (maps := len(np.unique(data.maps))) < MIN_MAPS:
        return f"{player} has replays on {maps} map(s): at least {MIN_MAPS} are needed"
    for y in (data.missed, data.off):
        if len({int(m) for m in data.maps[y]}) < 2:
            return f"{player} has too few misses to learn from"
    return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m osu_coach.miss")
    parser.add_argument("player", nargs="?", help="an osu! username; none: list them")
    parser.add_argument("--out", type=Path, default=REPORT_PATH)
    args = parser.parse_args(argv)

    counts, data = asyncio.run(read(args.player), loop_factory=asyncio.SelectorEventLoop)
    if data is None:
        for c in counts:
            print(f"{c.player}: {c.replays}")
        return 0
    if why := problem(args.player, data):
        print(why)
        return 1
    results = [
        evaluate(data, "Missed notes", data.missed),
        evaluate(data, "Notes hit outside the 300 window, or missed", data.off),
    ]
    for r in results:
        print(f"{r.target}: {r.count} of {r.notes}")
        for s in r.scores:
            shown = "-" if s.auc is None else f"{s.auc:.3f} [{s.low:.2f}-{s.high:.2f}]"
            print(f"  {s.name:22} AUC {shown}  log loss {s.log_loss:.4f}")
    effects = explain(data, data.missed)
    print("what raises the chance of a miss, steadily:")
    for e in effects:
        if e.steady * 2 > e.models:
            risk = e.riskiest
            print(f"  {e.feature:14} x{risk.odds:.2f} at {risk.low:.2f} to {risk.high:.2f}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    text = build_report(args.player, data, results, datetime.now(UTC).date(), effects)
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {args.out}")
    model = saved_model(data, results[0], effects)
    osu_id = asyncio.run(save(args.player, model), loop_factory=asyncio.SelectorEventLoop)
    if osu_id is None:
        print(f"not kept for the coach: {args.player} isn't a synced player (search for them)")
    else:
        print(f"kept for the coach: player {osu_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
