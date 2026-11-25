import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import api
from app.balls.events import EventBus, WallEvent
from app.balls.models import MemorySnapshot
from app.balls.service import LifecycleService
from app.balls.store import BallStore
from app.config import STATIC_DIR, Settings
from app.examples import ExampleRunner, Pacing


class FakeCloser:
    """Stands in for Orchestrator: closes the conversation the way its webhook would."""

    def __init__(self, lifecycle: LifecycleService, fail: set[str] | None = None) -> None:
        self.lifecycle = lifecycle
        self.fail = fail or set()
        self.closed: list[str] = []

    async def close_conversation(self, conversation_id: str) -> None:
        if conversation_id in self.fail:
            raise RuntimeError("Orchestrator said no")
        self.closed.append(conversation_id)
        await self.lifecycle.apply_status(conversation_id, "CLOSED")


class FakeMemory:
    """Returns nothing for the first `delay` calls, then the snapshot."""

    def __init__(self, snapshot: MemorySnapshot, delay: int = 1) -> None:
        self.snapshot = snapshot
        self.delay = delay
        self.calls = 0

    async def fetch(self, profile_id: str | None, conversation_id: str) -> MemorySnapshot:
        self.calls += 1
        return self.snapshot if self.calls > self.delay else MemorySnapshot()


class FakeRecall:
    def __init__(self, memories: list[str]) -> None:
        self.memories = memories
        self.calls: list[tuple[str, str | None, int]] = []

    async def recall(self, profile_id: str, query: str | None, limit: int) -> list[str]:
        self.calls.append((profile_id, query, limit))
        return self.memories[:limit]


# Example conversations at a pace tests can wait for: ~0.3 s from first message to sealed.
FAST = Pacing(inactive_after=10, closed_after=30, scale=0.002)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "wall.sqlite3",
        memory_poll_schedule=[0.01, 0.01, 0.01],
        twilio_conversation_configuration_id="conv_cfg",
        twilio_phone_number="+15555550100",
        twilio_voice_public_domain="wall.example.ngrok.app",
        twilio_emotion_operator_id="intelligence_operator_emotions",
        openai_api_key="test",
    )


@pytest.fixture
async def client(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    """The wall app without TAC."""
    bus = EventBus()
    store = BallStore(settings.db_path)
    app = FastAPI()
    app.state.settings = settings
    app.state.store = store
    app.state.bus = bus
    app.state.lifecycle = LifecycleService(
        store,
        bus,
        FakeMemory(MemorySnapshot(summary="A happy chat.", memories=["Loves dogs"]), delay=0),
        smoothing=0.5,
        poll_schedule=settings.memory_poll_schedule,
    )
    app.state.examples = ExampleRunner(store, app.state.lifecycle, FAST)
    app.state.closer = FakeCloser(app.state.lifecycle)
    app.state.memory = FakeRecall(["Loves dogs", "Has a cat called Miso", "Plays piano", "Bakes"])
    app.include_router(api.router)
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        c.app = app  # type: ignore[attr-defined]
        yield c
    await app.state.examples.shutdown()
    await app.state.lifecycle.shutdown()
    await store.close()


class Recorder:
    def __init__(self, bus: EventBus) -> None:
        self.events: list[WallEvent] = []
        bus.publish = self._capture(bus.publish)  # type: ignore[method-assign]

    def _capture(self, publish):  # noqa: ANN001, ANN202
        def wrapper(event: WallEvent) -> None:
            self.events.append(event)
            publish(event)

        return wrapper

    @property
    def types(self) -> list[str]:
        return [e.type.value for e in self.events]


async def settle() -> None:
    """Let background tasks run."""
    for _ in range(20):
        await asyncio.sleep(0.01)
