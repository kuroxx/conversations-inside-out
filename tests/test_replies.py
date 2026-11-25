import json
import logging
from types import SimpleNamespace

import pytest

from app.agent import AgentTurn
from app.balls.emotions import Emotion
from app.balls.events import EventBus, EventType
from app.balls.models import MemorySnapshot
from app.balls.service import LifecycleService
from app.balls.store import BallStore
from app.friend_call import FRIEND_HANDOFF, Escalation, needs_escalation
from app.twilio.agent_connect import ReplyHandler
from tests.conftest import FakeMemory


class FakeAgent:
    def __init__(self, turn: AgentTurn) -> None:
        self.turn = turn
        self.offers: list[bool] = []
        self.can_call: list[bool] = []
        self.hands_off = False
        self.forgotten: list[str] = []

    def forget(self, conversation_id: str) -> None:
        self.forgotten.append(conversation_id)

    async def reply(  # noqa: ANN001
        self, message, session, memory, *, handoff_tool=None, offer_friend=False
    ) -> AgentTurn:
        self.can_call.append(handoff_tool is not None)
        self.offers.append(offer_friend)
        if self.hands_off and handoff_tool:  # the model called the tool
            session.pending_handoff_data = handoff_tool(session)
        return self.turn


@pytest.fixture(autouse=True)
def _fake_handoff_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    """TAC's handoff tool needs a live TAC; stand in one that queues the payload it would."""

    def payload(session: SimpleNamespace) -> SimpleNamespace:
        data = {
            "conversationId": session.conversation_id,
            "storeId": "mem_store_1",
            "profileId": "",
            "attributes": {"route": FRIEND_HANDOFF, "reason": "asked"},
        }
        return SimpleNamespace(handoff_data=json.dumps(data))

    monkeypatch.setattr(
        "app.twilio.agent_connect.friend_handoff_tool",
        lambda tac, session: payload,
    )


def _session(conversation_id: str = "conv_1", channel: str = "SMS") -> SimpleNamespace:
    return SimpleNamespace(
        conversation_id=conversation_id,
        channel=channel,
        author_info=None,
        profile_id=None,
        profile=None,
        pending_handoff_data=None,
    )


def _lifecycle() -> LifecycleService:
    return LifecycleService(
        BallStore(None), EventBus(), FakeMemory(MemorySnapshot()), smoothing=0.5, poll_schedule=[]
    )


async def test_reply_puts_the_person_on_the_wall_and_learns_their_name() -> None:
    lifecycle = _lifecycle()
    handler = ReplyHandler(FakeAgent(AgentTurn(reply="Hi Julio!", name="Julio")), lifecycle, None)

    assert await handler("I'm Julio", _session(), None) == "Hi Julio!"
    assert lifecycle._store.get("conv_1").label == "Julio"


async def test_ended_conversation_is_forgotten() -> None:
    agent = FakeAgent(AgentTurn(reply="Hi Julio!", name="Julio"))
    handler = ReplyHandler(agent, _lifecycle(), None)
    await handler("I'm Julio", _session(), None)

    handler.forget("conv_1")
    assert "conv_1" not in handler._names
    assert agent.forgotten == ["conv_1"]


async def test_reply_still_goes_out_when_the_wall_fails(caplog: pytest.LogCaptureFixture) -> None:
    lifecycle = _lifecycle()

    async def broken(*args, **kwargs) -> None:  # noqa: ANN002, ANN003
        raise RuntimeError("database is locked")

    lifecycle.record_message = broken  # type: ignore[method-assign]
    lifecycle.set_name = broken  # type: ignore[method-assign]
    handler = ReplyHandler(FakeAgent(AgentTurn(reply="Hi Julio!", name="Julio")), lifecycle, None)

    with caplog.at_level(logging.ERROR):
        assert await handler("I'm Julio", _session(), None) == "Hi Julio!"
    assert "conv_1" in caplog.text
    assert "database is locked" in caplog.text


ESCALATION = Escalation(friend_number="+15555550199", threshold=0.5, min_messages=2)
SAD = {Emotion.SADNESS: 0.8, Emotion.ANXIETY: 0.1}


async def _sad_call(lifecycle: LifecycleService, scored: int = 2) -> None:
    await lifecycle.record_message("conv_1", channel="VOICE", address=None, profile_id=None)
    for i in range(scored):
        await lifecycle.record_emotion("conv_1", SAD, communication_id=f"c{i}")


async def test_name_is_saved_to_the_profile_and_a_failed_save_still_replies(
    caplog: pytest.LogCaptureFixture,
) -> None:
    saved = []

    async def save_first_name(profile_id: str, name: str) -> None:
        saved.append((profile_id, name))
        if len(saved) > 1:
            raise RuntimeError("Memory is down")

    async def first_name(profile_id: str) -> None:
        return None

    memory = SimpleNamespace(save_first_name=save_first_name, first_name=first_name)
    agent = FakeAgent(AgentTurn(reply="Hi Julio!", name="Julio"))
    handler = ReplyHandler(agent, _lifecycle(), memory)
    session = _session()
    session.profile_id = "mem_profile_1"

    assert await handler("I'm Julio", session, None) == "Hi Julio!"
    assert saved == [("mem_profile_1", "Julio")]

    again = _session("conv_2")
    again.profile_id = "mem_profile_1"
    with caplog.at_level(logging.ERROR):
        assert await handler("I'm Julio", again, None) == "Hi Julio!"
    assert "Memory is down" in caplog.text


async def test_sad_caller_is_offered_a_friend_once_then_handed_off_when_they_agree() -> None:
    lifecycle = _lifecycle()
    events = []
    lifecycle._bus.publish = events.append  # type: ignore[method-assign]
    await _sad_call(lifecycle)
    agent = FakeAgent(AgentTurn(reply="Would you like me to call a friend?"))
    memory = SimpleNamespace(store_id="mem_store_1")
    handler = ReplyHandler(agent, lifecycle, memory, ESCALATION)
    session = _session(channel="VOICE")

    await handler("Today was awful", session, None)
    assert agent.offers == [True]
    assert session.pending_handoff_data is None
    assert lifecycle._store.get("conv_1").escalation == "offered"

    agent.hands_off = True
    await handler("Yes please", session, None)
    assert agent.offers == [True, False]  # never offered twice
    assert json.loads(session.pending_handoff_data.handoff_data)["attributes"]["route"] == (
        FRIEND_HANDOFF
    )
    assert lifecycle._store.get("conv_1").escalation == "accepted"
    assert events[-1].type is EventType.ESCALATED


async def test_agreeing_by_text_after_the_call_does_not_hand_off() -> None:
    lifecycle = _lifecycle()
    await _sad_call(lifecycle)
    agent = FakeAgent(AgentTurn(reply="Would you like me to call a friend?"))
    handler = ReplyHandler(agent, lifecycle, SimpleNamespace(store_id="mem_store_1"), ESCALATION)
    await handler("Today was awful", _session(channel="VOICE"), None)
    await lifecycle.call_ended("conv_1")

    agent.hands_off = True
    agent.turn = AgentTurn(reply="Glad to hear it.")
    text = _session(channel="SMS")
    await handler("Yes please", text, None)
    assert text.pending_handoff_data is None
    assert lifecycle._store.get("conv_1").escalation == "offered"


async def test_caller_who_asks_for_a_friend_is_handed_off_without_an_offer() -> None:
    lifecycle = _lifecycle()
    await lifecycle.record_message("conv_1", channel="VOICE", address=None, profile_id=None)
    agent = FakeAgent(AgentTurn(reply="Connecting you now."))
    agent.hands_off = True
    handler = ReplyHandler(agent, lifecycle, SimpleNamespace(store_id="mem_store_1"), ESCALATION)
    session = _session(channel="VOICE")

    await handler("Can I talk to my friend?", session, None)
    assert agent.can_call == [True]
    assert agent.offers == [False]
    assert json.loads(session.pending_handoff_data.handoff_data)["attributes"]["route"] == (
        FRIEND_HANDOFF
    )
    assert lifecycle._store.get("conv_1").escalation == "accepted"


async def test_friend_call_is_never_mentioned_by_text() -> None:
    agent = FakeAgent(AgentTurn(reply="Hi!"))
    await ReplyHandler(agent, _lifecycle(), None, ESCALATION)("Hi", _session(), None)
    assert agent.can_call == [False]


async def test_no_handoff_when_turned_off() -> None:
    lifecycle = _lifecycle()
    await _sad_call(lifecycle)
    agent = FakeAgent(AgentTurn(reply="Okay!"))
    agent.hands_off = True
    session = _session(channel="VOICE")

    await ReplyHandler(agent, lifecycle, None)("Hi", session, None)  # escalation off
    assert agent.can_call == [False]
    assert agent.offers == [False]
    assert session.pending_handoff_data is None
    assert lifecycle._store.get("conv_1").escalation is None


async def test_needs_escalation() -> None:
    lifecycle = _lifecycle()
    await _sad_call(lifecycle, scored=1)
    ball = lifecycle._store.get("conv_1")
    rule = {"threshold": 0.5, "min_messages": 2}
    assert not needs_escalation(ball, **rule)  # one gloomy message isn't enough

    await lifecycle.record_emotion("conv_1", SAD, communication_id="c1")
    assert needs_escalation(ball, **rule)
    ball.on_call = False  # SMS, or the call has ended
    assert not needs_escalation(ball, **rule)

    await lifecycle.record_message("conv_2", channel="VOICE", address=None, profile_id=None)
    for i in range(3):
        await lifecycle.record_emotion("conv_2", {Emotion.JOY: 0.9}, communication_id=f"j{i}")
    assert not needs_escalation(lifecycle._store.get("conv_2"), **rule)
