"""Ball persistence: every ball in memory, with a write-through SQLite snapshot for restarts."""

import asyncio
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.balls.models import Ball


class BallStore:
    def __init__(self, db_path: Path | None) -> None:
        self._db_path = db_path
        self._balls: dict[str, Ball] = {}
        self._conn: sqlite3.Connection | None = None
        # One connection, used from worker threads one call at a time.
        self._db_lock = asyncio.Lock()

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            assert self._db_path is not None
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS balls (id TEXT PRIMARY KEY, data TEXT NOT NULL)"
            )
        return self._conn

    def _load_sync(self) -> list[Ball]:
        rows = self._connection().execute("SELECT data FROM balls").fetchall()
        return [Ball.model_validate_json(data) for (data,) in rows]

    def _save_sync(self, ball: Ball) -> None:
        with self._connection() as conn:  # commits; the connection stays open
            conn.execute(
                "INSERT OR REPLACE INTO balls (id, data) VALUES (?, ?)",
                (ball.id, ball.model_dump_json()),
            )

    def _delete_sync(self, ball_ids: list[str]) -> None:
        with self._connection() as conn:
            conn.executemany("DELETE FROM balls WHERE id = ?", [(i,) for i in ball_ids])

    async def _run[T](self, work: Callable[..., T], *args: Any) -> T:
        async with self._db_lock:
            return await asyncio.to_thread(work, *args)

    async def load(self) -> None:
        if self._db_path is None:
            return
        balls = await self._run(self._load_sync)
        self._balls = {ball.id: ball for ball in balls}

    async def save(self, ball: Ball) -> None:
        ball.updated_at = datetime.now(UTC)
        self._balls[ball.id] = ball
        if self._db_path is not None:
            await self._run(self._save_sync, ball)

    async def delete(self, ball_ids: list[str]) -> None:
        for ball_id in ball_ids:
            self._balls.pop(ball_id, None)
        if self._db_path is not None:
            await self._run(self._delete_sync, ball_ids)

    async def close(self) -> None:
        async with self._db_lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def get(self, ball_id: str) -> Ball | None:
        return self._balls.get(ball_id)

    def all(self) -> list[Ball]:
        return sorted(self._balls.values(), key=lambda b: b.created_at)

    def person_count(self) -> int:
        return len({b.person_key for b in self._balls.values()})

    def for_person(self, key: str) -> list[Ball]:
        return [b for b in self.all() if b.person_key == key]

    def people(self) -> list[tuple[Ball, int]]:
        """Latest ball and count per Memory profile, newest first. Examples have no profile."""
        by_profile: dict[str, list[Ball]] = {}
        for ball in self.all():
            if ball.profile_id:
                by_profile.setdefault(ball.profile_id, []).append(ball)
        people = [(balls[-1], len(balls)) for balls in by_profile.values()]
        return sorted(people, key=lambda p: p[0].updated_at, reverse=True)

    def latest_for_person(self, key: str, exclude_id: str | None = None) -> Ball | None:
        candidates = [b for b in self._balls.values() if b.person_key == key and b.id != exclude_id]
        return max(candidates, key=lambda b: b.created_at, default=None)
