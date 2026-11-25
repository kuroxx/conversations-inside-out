"""Turns Orchestrator status, Memory and Intelligence results into ball state and events."""

import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Protocol

from app.balls.emotions import Scores, blend
from app.balls.events import EventBus, EventType, WallEvent
from app.balls.insights import Trajectory, clean_topics
from app.balls.models import (
    Ball,
    BallStatus,
    ConversationStatus,
    EmotionPoint,
    EscalationState,
    MemorySnapshot,
    TrajectoryPoint,
    clean_name,
    person_key,
)
from app.balls.store import BallStore

logger = logging.getLogger(__name__)

_FINISHED = {BallStatus.SEALING, BallStatus.SEALED}


class MemoryReader(Protocol):
    async def fetch(self, profile_id: str | None, conversation_id: str) -> MemorySnapshot: ...


def transition(
    current: BallStatus, status: ConversationStatus
) -> tuple[BallStatus, EventType | None]:
    if current in _FINISHED:
        return current, None  # CLOSED is final in Orchestrator
    if status == "CLOSED":
        return BallStatus.SEALING, EventType.SEALING
    if status == "INACTIVE" and current is BallStatus.ACTIVE:
        return BallStatus.INACTIVE, EventType.INACTIVE
    if status == "ACTIVE" and current is BallStatus.INACTIVE:
        return BallStatus.ACTIVE, EventType.REOPENED
    return current, None


class LifecycleService:
    def __init__(
        self,
        store: BallStore,
        bus: EventBus,
        memory_reader: MemoryReader,
        *,
        smoothing: float,
        poll_schedule: Sequence[float],
    ) -> None:
        self._store = store
        self._bus = bus
        self._memory_reader = memory_reader
        self._smoothing = smoothing
        self._poll_schedule = list(poll_schedule)
        self._lock = asyncio.Lock()
        self._memory_polls: dict[str, asyncio.Task[None]] = {}

    def _publish(self, event_type: EventType, ball: Ball) -> None:
        self._bus.publish(WallEvent(type=event_type, data=ball.public()))

    def _cancel_memory_poll(self, conversation_id: str) -> None:
        task = self._memory_polls.pop(conversation_id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def record_message(
        self,
        conversation_id: str,
        *,
        channel: str,
        address: str | None,
        profile_id: str | None,
        name: str | None = None,
        person: str | None = None,
        example: bool = False,
    ) -> Ball:
        """`person` overrides the key from profile or address, which example balls lack."""
        async with self._lock:
            ball = self._store.get(conversation_id)
            if ball is None:
                key = person or person_key(profile_id, address)
                previous = self._store.latest_for_person(key, exclude_id=conversation_id)
                label = (
                    clean_name(name)
                    or (previous.label if previous else None)
                    or f"Stranger {self._store.person_count() + 1}"
                )
                ball = Ball(
                    id=conversation_id,
                    label=label,
                    person_key=key,
                    profile_id=profile_id,
                    previous_ball_id=previous.id if previous else None,
                    example=example,
                )
                event = EventType.CREATED
            elif ball.status is BallStatus.ACTIVE:
                event = None
            else:
                # Back before the conversation closed: Orchestrator keeps the same conversation.
                self._cancel_memory_poll(conversation_id)
                ball.status = BallStatus.ACTIVE
                event = EventType.REOPENED

            ball.profile_id = ball.profile_id or profile_id
            if channel not in ball.channels:
                ball.channels.append(channel)
            ball.last_channel = channel
            ball.on_call = channel == "VOICE" or ball.on_call
            ball.message_count += 1
            await self._store.save(ball)
            if event is not None:
                self._publish(event, ball)

        return ball

    async def record_emotion(
        self,
        conversation_id: str,
        scores: Scores,
        *,
        at: datetime | None = None,
        communication_id: str | None = None,
    ) -> Ball | None:
        async with self._lock:
            ball = self._store.get(conversation_id)
            if ball is None or ball.status in _FINISHED:
                return None  # not on the wall yet, or already sealed
            if communication_id and any(
                p.communication_id == communication_id for p in ball.timeline
            ):
                return ball  # CI delivered this message's score already
            ball.timeline.append(
                EmotionPoint(
                    at=at or datetime.now(UTC),
                    channel=ball.last_channel or "SMS",
                    scores=scores,
                    communication_id=communication_id,
                )
            )
            ball.timeline.sort(key=lambda p: p.at)  # results can arrive out of order
            ball.emotion = blend(ball.emotion, scores, self._smoothing)
            await self._store.save(ball)
            self._publish(EventType.EMOTION, ball)
            return ball

    async def record_trajectory(
        self,
        conversation_id: str,
        label: Trajectory,
        *,
        at: datetime | None = None,
        communication_id: str | None = None,
    ) -> Ball | None:
        async with self._lock:
            ball = self._store.get(conversation_id)
            if ball is None:
                return None
            if communication_id and any(
                p.communication_id == communication_id for p in ball.trajectory
            ):
                return ball  # CI delivered this window's result already
            ball.trajectory.append(
                TrajectoryPoint(
                    at=at or datetime.now(UTC), label=label, communication_id=communication_id
                )
            )
            ball.trajectory.sort(key=lambda p: p.at)  # results can arrive out of order
            await self._store.save(ball)
            self._publish(EventType.TRAJECTORY, ball)
            return ball

    async def record_topics(self, conversation_id: str, topics: list[str]) -> Ball | None:
        """Runs when the conversation closes, so unlike emotions it is wanted on a finished ball."""
        async with self._lock:
            ball = self._store.get(conversation_id)
            cleaned = clean_topics(topics)
            if ball is None or not cleaned or ball.topics == cleaned:
                return ball
            ball.topics = cleaned
            await self._store.save(ball)
            self._publish(EventType.TOPICS, ball)
            return ball

    async def set_name(self, conversation_id: str, name: str) -> Ball | None:
        """Relabels all the person's balls, earlier ones included."""
        label = clean_name(name)
        async with self._lock:
            ball = self._store.get(conversation_id)
            if ball is None or label is None or ball.label == label:
                return ball
            for other in self._store.for_person(ball.person_key):
                other.label = label
                await self._store.save(other)
                self._publish(EventType.NAMED, other)
            return ball

    async def apply_status(
        self, conversation_id: str, status: ConversationStatus, *, poll_memory: bool = True
    ) -> Ball | None:
        """Example balls pass `poll_memory=False` and attach their own memory instead."""
        async with self._lock:
            ball = self._store.get(conversation_id)
            if ball is None:
                return None  # e.g. ACTIVE on creation, before the first message
            new_status, event = transition(ball.status, status)
            if event is None:
                return ball
            ball.status = new_status
            if new_status is not BallStatus.ACTIVE:
                ball.on_call = False
            await self._store.save(ball)
            self._publish(event, ball)

            self._cancel_memory_poll(conversation_id)
            if poll_memory and new_status in (BallStatus.INACTIVE, BallStatus.SEALING):
                final = new_status is BallStatus.SEALING
                self._memory_polls[conversation_id] = asyncio.create_task(
                    self._poll_memory(conversation_id, ball.profile_id, final=final)
                )
            return ball

    async def _poll_memory(
        self, conversation_id: str, profile_id: str | None, *, final: bool
    ) -> None:
        """Wait for Twilio's summary (and, on close, observations) to land in Memory."""
        snapshot = MemorySnapshot()
        for delay in self._poll_schedule:
            await asyncio.sleep(delay)
            try:
                snapshot = await self._memory_reader.fetch(profile_id, conversation_id)
            except Exception:
                logger.exception("Memory recall failed for %s", conversation_id)
                continue
            # Inactive needs only the summary; sealing also waits for observations.
            if snapshot.summary and (snapshot.memories or not final):
                break
        if final or not snapshot.empty:
            try:
                await self.attach_memory(conversation_id, snapshot, final=final)
            except Exception:
                logger.exception("Attaching Memory failed for %s", conversation_id)

    async def attach_memory(
        self, conversation_id: str, snapshot: MemorySnapshot, *, final: bool
    ) -> Ball | None:
        """`final` seals the ball."""
        async with self._lock:
            self._cancel_memory_poll(conversation_id)
            ball = self._store.get(conversation_id)
            if ball is None:
                return None
            if snapshot.summary:
                ball.summary = snapshot.summary
            if snapshot.memories:
                ball.memories = snapshot.memories
            if final:
                ball.status = BallStatus.SEALED
                event = EventType.SEALED
            elif snapshot.empty:
                return ball
            else:
                event = EventType.SUMMARY
            await self._store.save(ball)
            self._publish(event, ball)
            return ball

    async def refresh_memory(self, conversation_id: str) -> Ball | None:
        """For observations that arrive after a ball sealed."""
        ball = self._store.get(conversation_id)
        if ball is None:
            return None
        snapshot = await self._memory_reader.fetch(ball.profile_id, conversation_id)
        return (
            await self.attach_memory(
                conversation_id, snapshot, final=ball.status is BallStatus.SEALED
            )
            or ball
        )

    async def remove(self, conversation_ids: list[str]) -> None:
        async with self._lock:
            for conversation_id in conversation_ids:
                self._cancel_memory_poll(conversation_id)
            await self._store.delete(conversation_ids)
        self._bus.publish(WallEvent(type=EventType.REMOVED, data={"ids": conversation_ids}))

    async def call_ended(self, conversation_id: str) -> Ball | None:
        async with self._lock:
            ball = self._store.get(conversation_id)
            if ball is None:
                return None
            ball.on_call = False
            await self._store.save(ball)
            self._publish(EventType.CALL_ENDED, ball)
            return ball

    async def mark_escalation(self, conversation_id: str, state: EscalationState) -> Ball | None:
        """The wall only hears about it once it's accepted."""
        async with self._lock:
            ball = self._store.get(conversation_id)
            if ball is None:
                return None
            ball.escalation = state
            await self._store.save(ball)
            if state == "accepted":
                self._publish(EventType.ESCALATED, ball)
            return ball

    async def shutdown(self) -> None:
        polls = list(self._memory_polls.values())
        self._memory_polls.clear()
        for task in polls:
            task.cancel()
        await asyncio.gather(*polls, return_exceptions=True)
