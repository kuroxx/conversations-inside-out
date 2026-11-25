from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent
PROMPTS_DIR = ROOT_DIR / "prompts"
STATIC_DIR = ROOT_DIR / "static"


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text().strip()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", extra="ignore")

    # TAC reads its own TWILIO_* variables; these are the ones the app needs too.
    twilio_conversation_configuration_id: str
    twilio_phone_number: str
    twilio_voice_public_domain: str
    twilio_emotion_operator_id: str
    # Optional so an app set up before these operators existed still starts; rerun scripts.setup.
    twilio_trajectory_operator_id: str | None = None
    twilio_topics_operator_id: str | None = None

    openai_api_key: str
    openai_model: str = "gpt-5.4-mini"

    history_turns: int = Field(default=20, ge=2)

    inactive_timeout_minutes: int = Field(default=1, ge=1)
    closed_timeout_minutes: int = Field(default=3, ge=1)

    # Seconds between Memory Recall attempts while waiting for Twilio's native summaries.
    memory_poll_schedule: list[float] = [5, 10, 15, 20, 30, 45, 60]

    # Weight of the newest message when blending the ball's colour (0..1).
    emotion_smoothing: float = Field(default=0.55, gt=0, le=1)

    # Who a sad or anxious caller is offered a call with. Escalation is off when unset.
    friend_phone_number: str | None = None
    # Blended sadness + anxiety (0..1) that triggers the offer, after this many scored messages.
    escalation_threshold: float = Field(default=0.5, gt=0, le=1)
    escalation_min_messages: int = Field(default=2, ge=1)

    db_path: Path = ROOT_DIR / "data" / "wall.sqlite3"

    host: str = "0.0.0.0"
    port: int = 8000


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # required fields come from the environment
