"""In-process pub/sub that fans wall events out to every connected browser."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from enum import StrEnum
from typing import Any

from pydantic import BaseModel


class EventType(StrEnum):
    SNAPSHOT = "wall.snapshot"
    CREATED = "ball.created"
    EMOTION = "ball.emotion"
    TRAJECTORY = "ball.trajectory"
    TOPICS = "ball.topics"
    INACTIVE = "ball.inactive"
    SUMMARY = "ball.summary"
    REOPENED = "ball.reopened"
    NAMED = "ball.named"
    SEALING = "ball.sealing"
    SEALED = "ball.sealed"
    CALL_ENDED = "ball.call_ended"
    ESCALATED = "ball.escalated"  # the caller accepted a call with their friend
    REMOVED = "balls.removed"  # data: {"ids": [...]}


class WallEvent(BaseModel):
    type: EventType
    data: dict[str, Any]


class EventBus:
    def __init__(self, queue_size: int = 256) -> None:
        self._subscribers: set[asyncio.Queue[WallEvent]] = set()
        self._queue_size = queue_size

    def publish(self, event: WallEvent) -> None:
        for queue in self._subscribers:
            if queue.full():  # a stalled browser drops its oldest event rather than blocking
                queue.get_nowait()
            queue.put_nowait(event)

    @asynccontextmanager
    async def subscribe(self) -> AsyncGenerator[asyncio.Queue[WallEvent], None]:
        queue: asyncio.Queue[WallEvent] = asyncio.Queue(maxsize=self._queue_size)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)
