from datetime import UTC, datetime

import pytest

from app.balls.emotions import Emotion
from app.balls.events import EventBus, EventType
from app.balls.models import BallStatus, MemorySnapshot, clean_name
from app.balls.service import LifecycleService, transition
from app.balls.store import BallStore
from tests.conftest import FakeMemory, Recorder, settle


def make_service(memory: FakeMemory | None = None) -> tuple[LifecycleService, Recorder]:
    bus = EventBus()
    recorder = Recorder(bus)
    service = LifecycleService(
        BallStore(None),
        bus,
        memory or FakeMemory(MemorySnapshot()),
        smoothing=0.5,
        poll_schedule=[0.01, 0.01, 0.01],
    )
    return service, recorder


async def message(
    service: LifecycleService,
    conv: str = "conv_1",
    profile: str = "p1",
    name: str | None = None,
):
    return await service.record_message(
        conv, channel="SMS", address="+14155550142", profile_id=profile, name=name
    )


@pytest.mark.parametrize(
    ("current", "status", "expected", "event"),
    [
        (BallStatus.ACTIVE, "INACTIVE", BallStatus.INACTIVE, EventType.INACTIVE),
        (BallStatus.INACTIVE, "ACTIVE", BallStatus.ACTIVE, EventType.REOPENED),
        (BallStatus.ACTIVE, "CLOSED", BallStatus.SEALING, EventType.SEALING),
        (BallStatus.INACTIVE, "CLOSED", BallStatus.SEALING, EventType.SEALING),
        (BallStatus.ACTIVE, "ACTIVE", BallStatus.ACTIVE, None),
        (BallStatus.SEALING, "ACTIVE", BallStatus.SEALING, None),
        (BallStatus.SEALED, "INACTIVE", BallStatus.SEALED, None),
    ],
)
def test_transition(current, status, expected, event) -> None:
    assert transition(current, status) == (expected, event)


async def test_first_message_creates_ball() -> None:
    service, recorder = make_service()
    ball = await message(service)
    assert ball.label == "Stranger 1"
    assert ball.last_channel == "SMS"
    assert recorder.types == ["ball.created"]
    assert ball.timeline == []


async def test_emotion_result_colours_the_ball() -> None:
    service, recorder = make_service()
    await message(service)
    ball = await service.record_emotion("conv_1", {Emotion.JOY: 0.9}, communication_id="c1")
    assert ball is not None
    assert recorder.types == ["ball.created", "ball.emotion"]
    assert ball.emotion[Emotion.JOY] == pytest.approx(1)
    assert [(p.channel, p.communication_id) for p in ball.timeline] == [("SMS", "c1")]


async def test_duplicate_emotion_result_is_dropped() -> None:
    service, recorder = make_service()
    await message(service)
    await service.record_emotion("conv_1", {Emotion.JOY: 0.9}, communication_id="c1")
    ball = await service.record_emotion("conv_1", {Emotion.ANGER: 0.9}, communication_id="c1")
    assert ball is not None
    assert len(ball.timeline) == 1
    assert recorder.types.count("ball.emotion") == 1


async def test_late_emotion_results_keep_timeline_order() -> None:
    service, _ = make_service()
    await message(service)
    later, earlier = (
        datetime(2026, 1, 1, 12, 0, 5, tzinfo=UTC),
        datetime(2026, 1, 1, 12, tzinfo=UTC),
    )
    await service.record_emotion("conv_1", {Emotion.JOY: 1}, at=later, communication_id="c2")
    ball = await service.record_emotion(
        "conv_1", {Emotion.FEAR: 1}, at=earlier, communication_id="c1"
    )
    assert ball is not None
    assert [p.communication_id for p in ball.timeline] == ["c1", "c2"]


async def test_emotion_for_unknown_or_sealed_ball_is_ignored() -> None:
    service, recorder = make_service(FakeMemory(MemorySnapshot(), delay=99))
    assert await service.record_emotion("conv_x", {Emotion.JOY: 1}) is None
    await message(service)
    await service.apply_status("conv_1", "CLOSED")
    assert await service.record_emotion("conv_1", {Emotion.JOY: 1}) is None
    assert "ball.emotion" not in recorder.types


async def test_inactive_fetches_native_summary() -> None:
    memory = FakeMemory(MemorySnapshot(summary="Talked about the weekend."))
    service, recorder = make_service(memory)
    await message(service)
    await settle()
    ball = await service.apply_status("conv_1", "INACTIVE")
    await settle()
    assert ball is not None
    assert ball.status is BallStatus.INACTIVE
    assert ball.summary == "Talked about the weekend."
    assert recorder.types[-2:] == ["ball.inactive", "ball.summary"]


async def test_message_while_inactive_reopens_same_ball() -> None:
    service, recorder = make_service(FakeMemory(MemorySnapshot(), delay=99))
    await message(service)
    await service.apply_status("conv_1", "INACTIVE")
    ball = await message(service)
    await settle()
    assert ball.status is BallStatus.ACTIVE
    assert ball.message_count == 2
    assert "ball.reopened" in recorder.types
    # The later ACTIVE webhook is a no-op once the message already reopened it.
    await service.apply_status("conv_1", "ACTIVE")
    assert recorder.types.count("ball.reopened") == 1


async def test_close_seals_with_summary_and_memories() -> None:
    memory = FakeMemory(MemorySnapshot(summary="A happy chat.", memories=["Loves dogs"]))
    service, recorder = make_service(memory)
    await message(service)
    await settle()
    await service.apply_status("conv_1", "CLOSED")
    await settle()
    ball = service._store.get("conv_1")
    assert ball is not None
    assert ball.status is BallStatus.SEALED
    assert ball.memories == ["Loves dogs"]
    assert recorder.types[-2:] == ["ball.sealing", "ball.sealed"]


async def test_close_seals_even_when_memory_never_arrives() -> None:
    service, recorder = make_service(FakeMemory(MemorySnapshot(), delay=99))
    await message(service)
    await service.apply_status("conv_1", "CLOSED")
    await settle()
    assert service._store.get("conv_1").status is BallStatus.SEALED
    assert recorder.types[-1] == "ball.sealed"


async def test_returning_person_links_to_previous_ball() -> None:
    service, _ = make_service()
    await message(service, conv="conv_1")
    await service.apply_status("conv_1", "CLOSED")
    ball = await message(service, conv="conv_2")
    assert ball.previous_ball_id == "conv_1"
    stranger = await message(service, conv="conv_3", profile="p2")
    assert stranger.previous_ball_id is None


async def test_status_for_unknown_conversation_is_ignored() -> None:
    service, recorder = make_service()
    assert await service.apply_status("conv_x", "INACTIVE") is None
    assert recorder.events == []


def test_clean_name() -> None:
    assert clean_name("  Maya  ") == "Maya"
    assert clean_name("Mary   Jane") == "Mary Jane"
    assert clean_name("x" * 40) == "x" * 24
    assert clean_name("   ") is None
    assert clean_name(None) is None


async def test_strangers_are_numbered_by_person() -> None:
    service, _ = make_service()
    first = await message(service, conv="conv_1", profile="p1")
    second = await message(service, conv="conv_2", profile="p2")
    assert (first.label, second.label) == ("Stranger 1", "Stranger 2")


async def test_name_on_profile_labels_the_ball() -> None:
    service, _ = make_service()
    ball = await message(service, name="Maya")
    assert ball.label == "Maya"


async def test_returning_stranger_keeps_their_label() -> None:
    service, _ = make_service()
    await message(service, conv="conv_1", profile="p1")
    await message(service, conv="conv_2", profile="p2")
    await service.apply_status("conv_1", "CLOSED")
    back = await message(service, conv="conv_3", profile="p1")
    assert back.label == "Stranger 1"


async def test_set_name_relabels_every_ball_of_that_person() -> None:
    service, recorder = make_service()
    await message(service, conv="conv_1", profile="p1")
    await service.apply_status("conv_1", "CLOSED")
    await message(service, conv="conv_2", profile="p1")
    await message(service, conv="conv_3", profile="p2")
    await service.set_name("conv_2", " Maya ")
    labels = {b.id: b.label for b in service._store.all()}
    assert labels == {"conv_1": "Maya", "conv_2": "Maya", "conv_3": "Stranger 2"}
    assert recorder.types.count("ball.named") == 2
    await service.set_name("conv_2", "Maya")
    assert recorder.types.count("ball.named") == 2


async def test_example_ball_is_created_as_an_example_in_one_save() -> None:
    service, _ = make_service()
    saves: list[bool] = []
    save = service._store.save

    async def recording_save(ball) -> None:  # noqa: ANN001
        saves.append(ball.example)
        await save(ball)

    service._store.save = recording_save  # type: ignore[method-assign]
    ball = await service.record_message(
        "example_1", channel="SMS", address=None, profile_id=None, person="k", example=True
    )
    assert ball.example
    assert saves == [True]


async def test_trajectory_results_are_kept_in_order_and_deduplicated() -> None:
    service, recorder = make_service()
    await message(service)
    later = datetime(2026, 11, 25, 10, 5, tzinfo=UTC)
    earlier = datetime(2026, 11, 25, 10, 0, tzinfo=UTC)
    await service.record_trajectory("conv_1", "improving", at=later, communication_id="c6")
    await service.record_trajectory("conv_1", "worsening", at=earlier, communication_id="c3")
    ball = await service.record_trajectory("conv_1", "steady", communication_id="c6")
    assert ball is not None
    assert [p.label for p in ball.trajectory] == ["worsening", "improving"]
    assert recorder.types.count("ball.trajectory") == 2
    assert await service.record_trajectory("nope", "steady") is None


async def test_topics_arrive_after_the_close_and_are_cleaned() -> None:
    service, recorder = make_service()
    await message(service)
    await service.apply_status("conv_1", "CLOSED", poll_memory=False)
    ball = await service.record_topics(
        "conv_1", ["  Nerves   before a talk ", "nerves before a talk", "", "x" * 80, "a", "b", "c"]
    )
    assert ball is not None
    assert ball.topics == ["nerves before a talk", "x" * 40, "a", "b"]
    assert recorder.types[-1] == "ball.topics"

    await service.record_topics("conv_1", ["nerves before a talk", "x" * 40, "a", "b"])
    assert recorder.types.count("ball.topics") == 1  # unchanged, nothing to announce
    await service.record_topics("conv_1", [])
    assert service._store.get("conv_1").topics == ["nerves before a talk", "x" * 40, "a", "b"]
