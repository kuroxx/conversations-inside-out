"""The wall's data: balls, their emotion timeline and the Memory snapshot attached to them."""

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from app.balls.emotions import Scores
from app.balls.insights import Trajectory

ConversationStatus = Literal["ACTIVE", "INACTIVE", "CLOSED"]
EscalationState = Literal["offered", "accepted"]

MAX_NAME_LENGTH = 24  # fits under a ball on the wall


class BallStatus(StrEnum):
    ACTIVE = "active"
    INACTIVE = "inactive"
    SEALING = "sealing"  # conversation closed, waiting for Twilio's summary and memories
    SEALED = "sealed"


class EmotionPoint(BaseModel):
    at: datetime
    channel: str
    scores: Scores  # raw per-message intensities, not the smoothed blend
    communication_id: str | None = None  # the scored message, to drop duplicate CI results


class TrajectoryPoint(BaseModel):
    at: datetime
    label: Trajectory
    communication_id: str | None = None  # the last message it covers, to drop duplicate CI results


class PublicBall(BaseModel):
    """What the wall is allowed to see. Fields added to `Ball` stay private unless added here."""

    id: str  # the Conversation Orchestrator conversation id
    label: str  # first name from Conversation Memory, or "Stranger N"; never the number
    channels: list[str] = Field(default_factory=list)
    last_channel: str | None = None  # channel of the latest message, for its emotion point
    status: BallStatus = BallStatus.ACTIVE
    emotion: Scores = Field(default_factory=dict)
    timeline: list[EmotionPoint] = Field(default_factory=list)
    trajectory: list[TrajectoryPoint] = Field(default_factory=list)  # one per few exchanges
    topics: list[str] = Field(default_factory=list)  # written when the conversation closes
    message_count: int = 0
    summary: str | None = None
    memories: list[str] = Field(default_factory=list)
    previous_ball_id: str | None = None
    on_call: bool = False
    escalation: EscalationState | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Ball(PublicBall):
    """One memory ball per Twilio conversation."""

    person_key: str  # stable hash of profile id or address
    profile_id: str | None = None
    example: bool = False  # added from the wall's button, not real traffic

    def public(self) -> dict:
        """For events; routes return `PublicBall` instead."""
        return self.model_dump(mode="json", include=set(PublicBall.model_fields))


class Person(BaseModel):
    """Someone found by name on the wall: one per Memory profile."""

    ball_id: str  # their latest ball; stands in for their profile, which the wall never sees
    label: str
    conversations: int
    last_seen: datetime
    emotion: Scores


class MemorySnapshot(BaseModel):
    """What Conversation Memory holds for one conversation so far."""

    summary: str | None = None
    memories: list[str] = Field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.summary and not self.memories


def person_key(profile_id: str | None, address: str | None) -> str:
    raw = profile_id or address or "unknown"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def clean_name(name: str | None) -> str | None:
    cleaned = " ".join((name or "").split())[:MAX_NAME_LENGTH].strip()
    return cleaned or None
