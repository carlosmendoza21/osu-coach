"""The miss model's data: a player's analyzed replays, note by note."""

import asyncio
from dataclasses import dataclass

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from osu_coach.difficulty import play_conditions
from osu_coach.miss.features import FEATURES, note_features, press_results, row
from osu_coach.miss.model import Dataset
from osu_coach.models import Replay, ReplayHit
from osu_coach.osu.files import BeatmapFiles
from osu_coach.osufile import parse_osu


@dataclass(frozen=True)
class ReplayCount:
    player: str
    replays: int


async def players(session: AsyncSession) -> list[ReplayCount]:
    """Who has analyzed replays, the most first."""
    stmt = (
        select(func.min(Replay.player_name), func.count())
        .where(Replay.analyzed_at.is_not(None))
        .group_by(func.lower(Replay.player_name))
        .order_by(func.count().desc(), func.lower(Replay.player_name))
    )
    return [ReplayCount(name, n) for name, n in await session.execute(stmt)]


async def load_dataset(session: AsyncSession, files: BeatmapFiles, player: str) -> Dataset:
    """Every circle and slider head in a player's analyzed replays (matched by name, in any
    letter case), with its features from the map's file."""
    replays = (
        await session.scalars(
            select(Replay)
            .where(
                func.lower(Replay.player_name) == player.lower(), Replay.analyzed_at.is_not(None)
            )
            .order_by(Replay.id)
        )
    ).all()
    x: list[tuple[float, ...]] = []
    missed: list[bool] = []
    off: list[bool] = []
    maps: list[int] = []
    for r in replays:
        assert r.beatmap_id is not None  # analyzed: its map was found
        path = await files.get(r.beatmap_id, r.beatmap_checksum)
        osu = parse_osu(await asyncio.to_thread(path.read_text, encoding="utf-8"))
        conditions = play_conditions(osu.difficulty, r.mods)
        features = note_features(osu, conditions)
        hits = await session.execute(
            select(ReplayHit.idx, ReplayHit.error_ms)
            .where(ReplayHit.replay_id == r.id)
            .order_by(ReplayHit.idx)
        )
        for idx, error_ms in hits:
            if idx not in features:
                continue  # a spinner: there's no press to miss
            a, b = press_results(error_ms, conditions)
            x.append(tuple(row(features[idx])))
            missed.append(a)
            off.append(b)
            maps.append(r.beatmap_id)
    return Dataset(
        x=np.array(x, dtype=np.float64).reshape(len(x), len(FEATURES)),
        missed=np.array(missed, dtype=np.bool_),
        off=np.array(off, dtype=np.bool_),
        maps=np.array(maps, dtype=np.int64),
        replays=len(replays),
    )
