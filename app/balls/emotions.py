"""The nine Inside Out emotions: colours, the Conversation Intelligence operator, blending."""

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.config import load_prompt


class Emotion(StrEnum):
    JOY = "joy"
    SADNESS = "sadness"
    ANGER = "anger"
    FEAR = "fear"
    DISGUST = "disgust"
    ANXIETY = "anxiety"
    ENVY = "envy"
    EMBARRASSMENT = "embarrassment"
    ENNUI = "ennui"


PALETTE: dict[Emotion, str] = {
    Emotion.JOY: "#FFD23F",
    Emotion.SADNESS: "#3A7BD5",
    Emotion.ANGER: "#E63946",
    Emotion.FEAR: "#8E44AD",
    Emotion.DISGUST: "#2ECC71",
    Emotion.ANXIETY: "#F77F00",
    Emotion.ENVY: "#1ABC9C",
    Emotion.EMBARRASSMENT: "#FF6FB5",
    Emotion.ENNUI: "#3D1F5C",
}

LABELS: dict[Emotion, str] = {
    Emotion.JOY: "Joy",
    Emotion.SADNESS: "Sadness",
    Emotion.ANGER: "Anger",
    Emotion.FEAR: "Fear",
    Emotion.DISGUST: "Disgust",
    Emotion.ANXIETY: "Anxiety",
    Emotion.ENVY: "Envy",
    Emotion.EMBARRASSMENT: "Embarrassment",
    Emotion.ENNUI: "Ennui",
}

Scores = dict[Emotion, float]


class EmotionScores(BaseModel):
    """Intensity from 0 to 1. The descriptions are part of the emotion operator's prompt."""

    joy: float = Field(description="Happiness, delight, gratitude, excitement")
    sadness: float = Field(description="Loss, disappointment, loneliness, grief")
    anger: float = Field(description="Frustration, irritation, outrage, unfairness")
    fear: float = Field(description="Danger, dread, being scared")
    disgust: float = Field(description="Revulsion, contempt, 'gross', disapproval")
    anxiety: float = Field(description="Worry about the future, stress, nervousness")
    envy: float = Field(description="Wanting what others have, comparison, jealousy")
    embarrassment: float = Field(description="Awkwardness, shame, self-consciousness")
    ennui: float = Field(description="Boredom, apathy, 'whatever', low energy")

    def as_scores(self) -> Scores:
        return {emotion: getattr(self, emotion.value) for emotion in Emotion}


class EmotionResult(EmotionScores):
    """CI runs on every communication, including agent replies."""

    latest_speaker: Literal["USER", "AGENT"] = Field(
        description="Who sent the most recent message in the conversation"
    )


def normalize(scores: Scores) -> Scores:
    """Weights that sum to 1. A message with no detectable emotion reads as ennui."""
    clipped = {e: min(max(scores.get(e, 0.0), 0.0), 1.0) for e in Emotion}
    total = sum(clipped.values())
    if total <= 0:
        return {e: (1.0 if e is Emotion.ENNUI else 0.0) for e in Emotion}
    return {e: v / total for e, v in clipped.items()}


def blend(previous: Scores | None, latest: Scores, weight: float) -> Scores:
    """Exponential moving average; `weight` is the newest message's share."""
    latest = normalize(latest)
    if not previous:
        return latest
    previous = normalize(previous)
    return normalize({e: previous[e] * (1 - weight) + latest[e] * weight for e in Emotion})


def dominant(scores: Scores) -> Emotion:
    return max(Emotion, key=lambda e: scores.get(e, 0.0))


OPERATOR_PROMPT = load_prompt("emotions")


def operator_output_schema() -> dict[str, Any]:
    """Only keywords CI accepts (it adds `required`). Key order makes it name the speaker first."""
    properties: dict[str, Any] = {
        "latest_speaker": {
            "type": "string",
            "enum": ["USER", "AGENT"],
            "description": EmotionResult.model_fields["latest_speaker"].description,
        }
    }
    for name, field in EmotionScores.model_fields.items():
        properties[name] = {"type": "number", "description": field.description}
    return {"type": "object", "properties": properties}
