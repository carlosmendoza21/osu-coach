"""Integration tests for osu_coach.miss.data against a real Postgres: whose analyzed replays
there are, and a player's notes with their features and what the presses did.

Run with:  uv run pytest -m integration
Needs:     Postgres (docker compose up -d postgres). Skips with the reason if it's missing.
Uses a separate `<db>_test` database (see conftest.py), map 22423 and replays on it, as
tests/integration/test_analysis_live.py.
"""

from pathlib import Path
from typing import cast

import numpy as np
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from osu_coach.difficulty import play_conditions
from osu_coach.miss.data import ReplayCount, load_dataset, players
from osu_coach.miss.features import FEATURES, note_features
from osu_coach.miss.model import Dataset
from osu_coach.osrfile import MOD_BITS
from osu_coach.osu.files import BeatmapFiles
from tests.integration.test_analysis_live import MAP, run_analysis
from tests.integration.test_replays_live import (
    MAP_22423,
    LookupOsu,
    db,
    empty_tables,
    fetch_map,
    store,
)
from tests.osrdata import osr, play
from tests.unit.test_beatmaps import FakeFiles

__all__ = ["db", "empty_tables"]  # the shared fixtures

pytestmark = pytest.mark.integration

NOTES = [i for i, h in enumerate(MAP.hit_objects) if h.kind != "spinner"]  # 251 of 254


async def add(db: AsyncEngine, tmp_path: Path, player: str, missed: tuple[int, ...] = (),
              error: int = 0, mods: int = 0, analyzed: bool = True) -> int:  # fmt: skip
    """A replay of map 22423: every note tapped `error` ms off, except those `missed`."""
    frames = play(MAP.hit_objects, errors=(error,), missed=missed)
    data = osr(checksum=MAP_22423, player=player, frames=frames, seed=None, mods=mods)
    replay_id = (await store(db, tmp_path, data)).id
    if analyzed:
        await run_analysis(db, tmp_path, replay_id)
    return replay_id


async def load(db: AsyncEngine, player: str) -> tuple[Dataset, FakeFiles]:
    files = FakeFiles()
    async with async_sessionmaker(db)() as session:
        return await load_dataset(session, cast(BeatmapFiles, files), player), files


async def test_a_players_notes(db: AsyncEngine, tmp_path: Path) -> None:
    await fetch_map(db, LookupOsu())
    # 60 ms late is a 100 on this map (OD 7: a 300 within 37.5 ms).
    await add(db, tmp_path, "Peppy", error=60)
    await add(db, tmp_path, "peppy", missed=(NOTES[-1],), mods=MOD_BITS["DT"])
    await add(db, tmp_path, "someone", missed=tuple(NOTES[1:]))
    await add(db, tmp_path, "peppy", error=5, analyzed=False)

    data, files = await load(db, "PEPPY")

    # Both of peppy's analyzed replays, whatever the letter case; no spinners.
    assert (data.replays, len(data.x)) == (2, 2 * len(NOTES))
    late, dt = slice(0, len(NOTES)), slice(len(NOTES), None)
    assert not data.missed[late].any() and data.off[late].all()
    assert list(np.flatnonzero(data.missed[dt])) == [len(NOTES) - 1]
    assert list(np.flatnonzero(data.off[dt])) == [len(NOTES) - 1]
    assert set(data.maps) == {22423}
    assert files.calls == [(22423, MAP_22423)] * 2  # the map the replay was played on

    # Each note has its own features, with its replay's mods.
    for part, mods in ((late, ()), (dt, ("DT",))):
        want = note_features(MAP, play_conditions(MAP.difficulty, mods))
        np.testing.assert_allclose(
            data.x[part], [[getattr(want[i], f) for f in FEATURES] for i in NOTES]
        )


async def test_a_player_without_replays(db: AsyncEngine) -> None:
    data, _ = await load(db, "nobody")

    assert (data.replays, data.x.shape) == (0, (0, len(FEATURES)))


async def test_who_has_analyzed_replays(db: AsyncEngine, tmp_path: Path) -> None:
    await fetch_map(db, LookupOsu())
    await add(db, tmp_path, "someone")
    await add(db, tmp_path, "peppy", error=1)
    await add(db, tmp_path, "Peppy", error=2)
    await add(db, tmp_path, "waiting", analyzed=False)

    async with async_sessionmaker(db)() as session:
        got = await players(session)

    assert [(c.player.lower(), c.replays) for c in got] == [("peppy", 2), ("someone", 1)]
    assert all(isinstance(c, ReplayCount) for c in got)
