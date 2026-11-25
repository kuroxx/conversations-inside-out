import pytest

from app.balls.emotions import (
    OPERATOR_PROMPT,
    Emotion,
    EmotionResult,
    EmotionScores,
    blend,
    dominant,
    normalize,
    operator_output_schema,
)
from app.config import load_prompt


def test_normalize_sums_to_one() -> None:
    weights = normalize({Emotion.JOY: 0.8, Emotion.FEAR: 0.2})
    assert sum(weights.values()) == pytest.approx(1)
    assert weights[Emotion.JOY] == pytest.approx(0.8)


def test_normalize_empty_reads_as_ennui() -> None:
    weights = normalize({})
    assert weights[Emotion.ENNUI] == 1
    assert dominant(weights) is Emotion.ENNUI


def test_normalize_clips_out_of_range() -> None:
    weights = normalize({Emotion.ANGER: 5, Emotion.SADNESS: -1})
    assert weights[Emotion.ANGER] == 1
    assert weights[Emotion.SADNESS] == 0


def test_blend_moves_towards_latest() -> None:
    joy = {Emotion.JOY: 1.0}
    anger = {Emotion.ANGER: 1.0}
    mixed = blend(joy, anger, weight=0.25)
    assert mixed[Emotion.JOY] == pytest.approx(0.75)
    assert mixed[Emotion.ANGER] == pytest.approx(0.25)
    assert blend(None, anger, weight=0.25)[Emotion.ANGER] == 1


def test_emotion_scores_schema_covers_every_emotion() -> None:
    assert set(EmotionScores.model_fields) == {e.value for e in Emotion}
    scores = EmotionScores(**{e.value: 0.1 for e in Emotion}).as_scores()
    assert set(scores) == set(Emotion)


def test_operator_schema_matches_the_result_model() -> None:
    schema = operator_output_schema()
    assert schema["type"] == "object"
    assert list(schema["properties"])[0] == "latest_speaker"
    assert set(schema["properties"]) == set(EmotionResult.model_fields)
    # Conversation Intelligence fills these in itself and rejects length/uniqueness keywords.
    assert not {"required", "additionalProperties"} & set(schema)
    for prop in schema["properties"].values():
        assert set(prop) <= {"type", "enum", "description"}


def test_operator_prompt_loads_from_the_prompts_folder() -> None:
    assert OPERATOR_PROMPT == load_prompt("emotions")
    assert "latest_speaker" in OPERATOR_PROMPT
