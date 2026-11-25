import asyncio

import httpx
import pytest

from app import examples
from app.balls.events import EventBus
from app.balls.models import BallStatus, MemorySnapshot
from app.balls.service import LifecycleService
from app.balls.store import BallStore
from app.examples import ExampleRunner
from tests.conftest import FAST, FakeMemory, Recorder


@pytest.fixture(autouse=True)
def predictable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every example shares a name and never comes back, unless a test says otherwise."""
    monkeypatch.setattr(examples, "UNNAMED_SHARE", 0.0)
    monkeypatch.setattr(examples, "COMEBACK_SHARE", 0.0)


def make_runner() -> tuple[ExampleRunner, BallStore, Recorder, FakeMemory]:
    bus = EventBus()
    recorder = Recorder(bus)
    store = BallStore(None)
    memory = FakeMemory(MemorySnapshot(summary="from Twilio"), delay=0)
    lifecycle = LifecycleService(store, bus, memory, smoothing=0.5, poll_schedule=[0.01])
    return ExampleRunner(store, lifecycle, FAST), store, recorder, memory


async def until_sealed(store: BallStore, ball_id: str) -> None:
    for _ in range(200):
        if store.get(ball_id).status is BallStatus.SEALED:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"{ball_id} never sealed")


SMS_ORDER = ["ball.created", "ball.named", "ball.inactive", "ball.summary"]
VOICE_ORDER = ["ball.created", "ball.named", "ball.call_ended"]  # calls close on hang-up


@pytest.mark.parametrize(("channel", "before_close"), [("SMS", SMS_ORDER), ("VOICE", VOICE_ORDER)])
async def test_example_plays_the_whole_lifecycle(
    monkeypatch: pytest.MonkeyPatch, channel: str, before_close: list[str]
) -> None:
    monkeypatch.setattr(examples, "CHANNELS", (channel,))
    runner, store, recorder, memory = make_runner()
    ball = await runner.add()
    assert ball.label == "Stranger 1" and ball.example
    await until_sealed(store, ball.id)

    sealed = store.get(ball.id)
    assert sealed.label in examples.NAMES
    assert sealed.summary and sealed.memories
    assert len(sealed.timeline) == sealed.message_count == 3
    assert memory.calls == 0
    assert sealed.topics
    assert len(sealed.trajectory) == 1  # one window of exchanges, finished with the last message
    order = [t for t in recorder.types if t not in ("ball.emotion", "ball.trajectory")]
    assert order == [*before_close, "ball.sealing", "ball.topics", "ball.sealed"]
    assert "example" not in sealed.public()


async def test_sms_example_can_come_back_while_inactive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(examples, "COMEBACK_SHARE", 1.0)
    monkeypatch.setattr(examples, "CHANNELS", ("SMS",))
    runner, store, recorder, _ = make_runner()
    ball = await runner.add()
    await until_sealed(store, ball.id)
    assert "ball.reopened" in recorder.types
    assert store.get(ball.id).message_count == 4


async def test_voice_example_never_goes_inactive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(examples, "COMEBACK_SHARE", 1.0)
    monkeypatch.setattr(examples, "CHANNELS", ("VOICE",))
    runner, store, recorder, _ = make_runner()
    ball = await runner.add()
    await until_sealed(store, ball.id)
    assert "ball.inactive" not in recorder.types
    assert "ball.reopened" not in recorder.types


async def test_same_person_links_to_their_earlier_ball() -> None:
    runner, store, _, _ = make_runner()
    first = await runner.add()
    await until_sealed(store, first.id)
    again = await runner.add(same_person_as=first.id)
    assert again.previous_ball_id == first.id
    assert again.label == store.get(first.id).label
    assert store.person_count() == 1
    await runner.shutdown()


async def test_same_person_seals_their_open_example_first() -> None:
    runner, store, _, _ = make_runner()
    first = await runner.add()
    again = await runner.add(same_person_as=first.id)
    assert store.get(first.id).status is BallStatus.SEALED
    assert again.previous_ball_id == first.id
    await runner.shutdown()


async def test_unknown_ball_cannot_be_followed() -> None:
    runner, _, _, _ = make_runner()
    with pytest.raises(LookupError):
        await runner.add(same_person_as="nope")


async def test_resume_seals_examples_cut_off_by_a_restart() -> None:
    runner, store, _, _ = make_runner()
    ball = await runner.add()
    await runner.shutdown()
    await runner.resume()
    assert store.get(ball.id).status is BallStatus.SEALED


async def test_examples_api(client: httpx.AsyncClient) -> None:
    created = await client.post("/api/examples", json={})
    assert created.status_code == 201
    ball = created.json()
    assert ball["status"] == "active" and "example" not in ball

    linked = await client.post("/api/examples", json={"same_person_as": ball["id"]})
    assert linked.json()["previous_ball_id"] == ball["id"]

    missing = await client.post("/api/examples", json={"same_person_as": "nope"})
    assert missing.status_code == 404
