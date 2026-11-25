"""The Conversation Intelligence operators beyond emotion: mood trajectory and topics."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.config import load_prompt

Trajectory = Literal["improving", "steady", "worsening"]

MAX_TOPICS = 4
MAX_TOPIC_LENGTH = 40


class TrajectoryResult(BaseModel):
    trajectory: Trajectory = Field(
        description="How the person's mood moved over the most recent exchanges"
    )


class TopicsResult(BaseModel):
    topics: list[str] = Field(description="Up to four short topics, most important first")


TRAJECTORY_PROMPT = load_prompt("trajectory")
TOPICS_PROMPT = load_prompt("topics")


def trajectory_output_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "trajectory": {
                "type": "string",
                "enum": ["improving", "steady", "worsening"],
                "description": TrajectoryResult.model_fields["trajectory"].description,
            }
        },
    }


def topics_output_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "topics": {
                "type": "array",
                "items": {"type": "string"},
                "description": TopicsResult.model_fields["topics"].description,
            }
        },
    }


def clean_topics(topics: list[str]) -> list[str]:
    """Trimmed, de-duplicated and capped, so a chatty operator can't overflow the panel."""
    seen: dict[str, None] = {}
    for topic in topics:
        cleaned = " ".join(topic.split())[:MAX_TOPIC_LENGTH].strip().lower()
        if cleaned:
            seen.setdefault(cleaned)
    return list(seen)[:MAX_TOPICS]
