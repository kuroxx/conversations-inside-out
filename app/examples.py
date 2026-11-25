"""Scripted example balls that drive `LifecycleService` like real traffic, without Twilio."""

import asyncio
import logging
import random
import secrets
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any

from app.balls.emotions import Emotion, Scores
from app.balls.insights import Trajectory
from app.balls.models import Ball, BallStatus, MemorySnapshot, person_key
from app.balls.service import LifecycleService
from app.balls.store import BallStore

logger = logging.getLogger(__name__)

E = Emotion
NAMES = (
    "Ava", "Leo", "Priya", "Mateo", "Sana", "Noah", "Yuki", "Amara", "Finn", "Zara",
    "Omar", "Ines", "Kai", "Lena", "Ravi", "Maya", "Theo", "Aisha", "Jonas", "Nia",
)  # fmt: skip
UNNAMED_SHARE = 0.25  # how often an example stays a stranger
COMEBACK_SHARE = 0.35  # how often a texter messages again while inactive
CHANNELS = ("SMS", "VOICE")


@dataclass(frozen=True)
class Story:
    moods: list[Scores]  # one emotion reading per message
    summary: str
    memories: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)


STORIES = (
    Story(
        moods=[{E.ANXIETY: 0.6, E.FEAR: 0.3}, {E.JOY: 0.5, E.ANXIETY: 0.3}, {E.JOY: 0.9}],
        summary="Shared how nervous they were before their first half marathon, and how proud "
        "they felt crossing the finish line.",
        memories=["Ran their first half marathon this weekend", "Trains with a running club"],
        topics=["first half marathon", "pre-race nerves"],
    ),
    Story(
        moods=[{E.SADNESS: 0.7}, {E.SADNESS: 0.5, E.JOY: 0.3}, {E.JOY: 0.6, E.SADNESS: 0.3}],
        summary="Talked about missing their grandmother and remembered baking her lemon cake "
        "together every summer.",
        memories=[
            "Bakes their grandmother's lemon cake recipe",
            "Grandmother passed away last year",
        ],
        topics=["missing grandmother", "baking lemon cake"],
    ),
    Story(
        moods=[{E.ANGER: 0.7, E.DISGUST: 0.3}, {E.ANGER: 0.4, E.ENNUI: 0.3}, {E.JOY: 0.4}],
        summary="Vented about a cancelled train on the way to the event, then laughed about "
        "the stranger who shared their umbrella.",
        memories=["Commutes by train", "Arrived at the event in the rain"],
        topics=["cancelled train", "rainy commute"],
    ),
    Story(
        moods=[{E.JOY: 0.8}, {E.JOY: 0.7, E.EMBARRASSMENT: 0.4}, {E.JOY: 0.9}],
        summary="Excitedly described their dog learning to swim at the beach, including a "
        "very undignified first attempt.",
        memories=["Has a golden retriever called Biscuit", "Goes to the beach most weekends"],
        topics=["dog learning to swim", "beach weekends"],
    ),
    Story(
        moods=[{E.ENVY: 0.6, E.SADNESS: 0.2}, {E.ENVY: 0.3, E.ANXIETY: 0.4}, {E.JOY: 0.5}],
        summary="Admitted feeling envious of a friend's new job abroad, and decided to start "
        "planning a trip of their own.",
        memories=["Best friend just moved to Lisbon", "Wants to travel more next year"],
        topics=["friend's job abroad", "planning a trip"],
    ),
    Story(
        moods=[{E.ENNUI: 0.7}, {E.ENNUI: 0.4, E.JOY: 0.3}, {E.JOY: 0.6, E.EMBARRASSMENT: 0.3}],
        summary="Started off bored in the queue, then confessed to singing karaoke badly at a "
        "work party last week.",
        memories=["Sang karaoke at a work party", "Favourite song is Dancing Queen"],
        topics=["karaoke at a work party"],
    ),
    Story(
        moods=[{E.EMBARRASSMENT: 0.7}, {E.EMBARRASSMENT: 0.4, E.JOY: 0.4}, {E.JOY: 0.8}],
        summary="Told the story of waving back at someone who was waving at the person behind "
        "them, and how they now find it hilarious.",
        memories=["Laughs at their own awkward moments"],
        topics=["an awkward wave"],
    ),
)


@dataclass(frozen=True)
class Pacing:
    """Seconds for each step; `scale` shrinks them all."""

    inactive_after: float
    closed_after: float
    scale: float = 1.0

    def wait(self, low: float, high: float | None = None) -> Coroutine[Any, Any, None]:
        seconds = low if high is None else random.uniform(low, high)
        return asyncio.sleep(seconds * self.scale)


class ExampleRunner:
    def __init__(self, store: BallStore, lifecycle: LifecycleService, pacing: Pacing) -> None:
        self._store = store
        self._lifecycle = lifecycle
        self._pacing = pacing
        self._scripts: dict[str, asyncio.Task[None]] = {}
        self._stories: dict[str, Story] = {}

    async def add(self, same_person_as: str | None = None) -> Ball:
        if same_person_as is None:
            key, name = person_key(f"example:{secrets.token_hex(8)}", None), self._unused_name()
        else:
            previous = self._store.get(same_person_as)
            if previous is None:
                raise LookupError(same_person_as)
            # One person has one open conversation: finish the earlier example first.
            if previous.example and previous.status is not BallStatus.SEALED:
                await self.seal(previous.id)
            key, name = previous.person_key, None  # keeps their label

        conversation_id = f"example_{secrets.token_hex(8)}"
        channel = random.choice(CHANNELS)
        ball = await self._lifecycle.record_message(
            conversation_id,
            channel=channel,
            address=None,
            profile_id=None,
            person=key,
            example=True,
        )
        story = random.choice(STORIES)
        self._stories[conversation_id] = story
        task = asyncio.create_task(self._play(ball, story, channel, name))
        self._scripts[conversation_id] = task
        task.add_done_callback(lambda _: self._forget(conversation_id))
        return ball

    def _forget(self, conversation_id: str) -> None:
        self._scripts.pop(conversation_id, None)
        self._stories.pop(conversation_id, None)

    async def resume(self) -> None:
        """Scripts don't survive a restart: seal any example that was mid-conversation."""
        for ball in self._store.all():
            if ball.example and ball.status is not BallStatus.SEALED:
                await self.seal(ball.id)

    async def shutdown(self) -> None:
        for task in list(self._scripts.values()):
            task.cancel()
        await asyncio.gather(*self._scripts.values(), return_exceptions=True)

    def count(self) -> int:
        return sum(1 for b in self._store.all() if b.example)

    async def clear(self) -> int:
        """Real conversations stay."""
        await self.shutdown()
        self._scripts.clear()
        self._stories.clear()
        ids = [b.id for b in self._store.all() if b.example]
        await self._lifecycle.remove(ids)
        return len(ids)

    def _unused_name(self) -> str | None:
        if random.random() < UNNAMED_SHARE:
            return None
        taken = {b.label for b in self._store.all()}
        free = [n for n in NAMES if n not in taken]
        return random.choice(free) if free else None

    async def seal(self, conversation_id: str) -> None:
        """Keeps the story's summary and memories if it's still running."""
        story = self._stories.pop(conversation_id, None)
        task = self._scripts.pop(conversation_id, None)
        if task is not None:
            task.cancel()
        snapshot = (
            MemorySnapshot(summary=story.summary, memories=story.memories)
            if story
            else MemorySnapshot()
        )
        await self._lifecycle.apply_status(conversation_id, "CLOSED", poll_memory=False)
        if story:
            await self._lifecycle.record_topics(conversation_id, story.topics)
        await self._lifecycle.attach_memory(conversation_id, snapshot, final=True)

    async def _play(self, ball: Ball, story: Story, channel: str, name: str | None) -> None:
        conv, wait, lifecycle = ball.id, self._pacing.wait, self._lifecycle
        try:
            for i, mood in enumerate(story.moods):
                if i:
                    await wait(6, 14)  # the agent replies, the person types or speaks again
                    await self._message(ball, channel)
                await wait(2, 4)  # Conversation Intelligence latency
                await lifecycle.record_emotion(conv, jitter(mood), communication_id=f"{conv}_{i}")
                if i == len(story.moods) - 1:
                    await lifecycle.record_trajectory(
                        conv, trajectory_of(story.moods), communication_id=f"{conv}_trajectory"
                    )
                if i == 0 and name:
                    await wait(3, 6)  # they answer the agent's "what should I call you?"
                    await lifecycle.set_name(conv, name)

            if channel == "VOICE":
                # Voice has no timeouts: the call closes on hang-up, never inactive.
                await wait(3, 6)  # they say goodbye and hang up
                await lifecycle.call_ended(conv)
                await lifecycle.apply_status(conv, "CLOSED", poll_memory=False)
            else:
                await self._go_quiet(ball, story, channel)

            await lifecycle.record_topics(conv, story.topics)
            await wait(4, 8)  # observations land a little after the close
            snapshot = MemorySnapshot(summary=story.summary, memories=story.memories)
            await lifecycle.attach_memory(conv, snapshot, final=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Example conversation %s failed", conv)

    async def _go_quiet(self, ball: Ball, story: Story, channel: str) -> None:
        """A texter stops replying: inactive with a summary, maybe back once, then closed."""
        conv, wait, lifecycle = ball.id, self._pacing.wait, self._lifecycle
        await wait(self._pacing.inactive_after)
        await lifecycle.apply_status(conv, "INACTIVE", poll_memory=False)
        await wait(5, 10)  # Twilio writes the summary
        await lifecycle.attach_memory(conv, MemorySnapshot(summary=story.summary), final=False)

        if random.random() < COMEBACK_SHARE:
            await wait(5, 15)
            await self._message(ball, channel)  # reopens the same ball
            await wait(2, 4)
            await lifecycle.record_emotion(
                conv, jitter(story.moods[-1]), communication_id=f"{conv}_back"
            )
            await wait(self._pacing.inactive_after)
            await lifecycle.apply_status(conv, "INACTIVE", poll_memory=False)

        await wait(self._pacing.closed_after - self._pacing.inactive_after)
        await lifecycle.apply_status(conv, "CLOSED", poll_memory=False)

    async def _message(self, ball: Ball, channel: str) -> None:
        await self._lifecycle.record_message(
            ball.id, channel=channel, address=None, profile_id=None, person=ball.person_key
        )


def trajectory_of(moods: list[Scores]) -> Trajectory:
    """How the story's mood moved from its first message to its last."""

    def positivity(mood: Scores) -> float:
        return mood.get(E.JOY, 0.0) - sum(v for e, v in mood.items() if e is not E.JOY)

    change = positivity(moods[-1]) - positivity(moods[0])
    return "improving" if change > 0.2 else "worsening" if change < -0.2 else "steady"


def jitter(mood: Scores, spread: float = 0.15) -> Scores:
    """Vary a mood a little so no two examples look the same."""
    scores: Scores = {}
    for emotion in Emotion:
        base = mood.get(emotion, 0.0)
        wobble = random.uniform(-spread, spread) if base else 0.0
        trace = random.uniform(0, 0.05)  # real messages carry a little of everything
        scores[emotion] = min(1.0, max(0.0, base + wobble + trace))
    return scores
