"""Route dependencies read from `app.state`, so tests can swap in fakes."""

from typing import Annotated, Protocol

from fastapi import Depends
from fastapi.requests import HTTPConnection

from app.balls.events import EventBus
from app.balls.service import LifecycleService
from app.balls.store import BallStore
from app.config import Settings
from app.examples import ExampleRunner


class MemoryRecall(Protocol):
    async def recall(self, profile_id: str, query: str | None, limit: int) -> list[str]: ...


class ConversationCloser(Protocol):
    async def close_conversation(self, conversation_id: str) -> None: ...


def get_app_settings(conn: HTTPConnection) -> Settings:
    return conn.app.state.settings


def get_store(conn: HTTPConnection) -> BallStore:
    return conn.app.state.store


def get_bus(conn: HTTPConnection) -> EventBus:
    return conn.app.state.bus


def get_lifecycle(conn: HTTPConnection) -> LifecycleService:
    return conn.app.state.lifecycle


def get_memory(conn: HTTPConnection) -> MemoryRecall:
    return conn.app.state.memory


def get_examples(conn: HTTPConnection) -> ExampleRunner:
    return conn.app.state.examples


def get_closer(conn: HTTPConnection) -> ConversationCloser:
    return conn.app.state.closer


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
StoreDep = Annotated[BallStore, Depends(get_store)]
BusDep = Annotated[EventBus, Depends(get_bus)]
LifecycleDep = Annotated[LifecycleService, Depends(get_lifecycle)]
MemoryDep = Annotated[MemoryRecall, Depends(get_memory)]
ExamplesDep = Annotated[ExampleRunner, Depends(get_examples)]
CloserDep = Annotated[ConversationCloser, Depends(get_closer)]
