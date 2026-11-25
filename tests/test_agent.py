import json
from types import SimpleNamespace

import httpx
from openai import AsyncOpenAI
from tac.models.memory import ProfileResponse
from tac.models.session import ConversationSession

from app.agent import FALLBACK_REPLY, INSTRUCTIONS, Agent, AgentTurn
from app.friend_call import CALL_FRIEND, FRIEND_HANDOFF, FRIEND_TOOL, friend_handoff_tool
from app.twilio.memory import first_name


def profile(traits: dict) -> ProfileResponse:
    return ProfileResponse(id="mem_profile_1", createdAt="2026-11-18T10:00:00Z", traits=traits)


def openai_replying(text: str, requests: list[dict]) -> AsyncOpenAI:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "resp_1",
                "object": "response",
                "created_at": 0,
                "model": "model",
                "parallel_tool_calls": False,
                "tool_choice": "auto",
                "tools": [],
                "output": [
                    {
                        "id": "msg_1",
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": text, "annotations": []}],
                    }
                ],
            },
        )

    return AsyncOpenAI(
        api_key="test", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


def test_first_name_from_profile_traits() -> None:
    assert first_name(profile({"Contact": {"firstName": " Maya "}})) == "Maya"
    assert first_name(profile({"Contact": {"phone": "+14155550142"}})) is None
    assert first_name(None) is None


def test_agent_prompt_asks_for_the_name_field_the_turn_schema_has() -> None:
    assert "`name`" in INSTRUCTIONS
    assert "name" in AgentTurn.model_fields


def test_friend_rules_name_the_tool_the_handoff_tool_is_created_with() -> None:
    assert f"`{FRIEND_TOOL}`" in CALL_FRIEND
    assert "call_friend" not in AgentTurn.model_fields
    assert FRIEND_TOOL not in INSTRUCTIONS  # only added when a call can be handed off


def test_agent_prompt_loads_from_the_prompts_folder() -> None:
    assert INSTRUCTIONS.startswith("You are named")


async def test_agent_replies_with_the_structured_turn() -> None:
    requests: list[dict] = []
    reply = json.dumps({"reply": "  Lovely to meet you, Maya!  ", "name": "Maya"})
    agent = Agent(openai_replying(reply, requests), "model", history_turns=4)
    session = ConversationSession(conversation_id="conv_1", channel="SMS")

    turn = await agent.reply("Call me Maya", session, None)

    assert (turn.reply, turn.name) == ("Lovely to meet you, Maya!", "Maya")
    assert requests[0]["text"]["format"]["strict"] is True
    assert requests[0]["instructions"].startswith(INSTRUCTIONS)
    assert agent._history["conv_1"][-1] == {"role": "assistant", "content": turn.reply}


async def test_agent_falls_back_when_the_model_returns_garbage() -> None:
    agent = Agent(openai_replying("not json", []), "model", history_turns=4)
    session = ConversationSession(conversation_id="conv_1", channel="SMS")

    assert (await agent.reply("Hi", session, None)).reply == FALLBACK_REPLY


def test_agent_forgets_an_ended_conversation() -> None:
    agent = Agent(AsyncOpenAI(api_key="test"), "model", history_turns=4)
    agent._history["conv_1"] = [{"role": "user", "content": "Hi"}]
    agent._history["conv_2"] = [{"role": "user", "content": "Hey"}]

    agent.forget("conv_1")
    assert list(agent._history) == ["conv_2"]


async def test_friend_tool_queues_the_relay_end_without_touching_the_conversation() -> None:
    tac = SimpleNamespace(conversation_memory_client=SimpleNamespace(store_id="mem_store_1"))
    session = ConversationSession(
        conversation_id="conv_1", channel="VOICE", profile_id="mem_profile_1"
    )
    tool = friend_handoff_tool(tac, session)  # type: ignore[arg-type]

    assert tool.name == FRIEND_TOOL
    assert await tool(reason="They asked") == {"status": "handoff_initiated"}

    queued = json.loads(session.pending_handoff_data.handoff_data)
    assert queued["conversationId"] == "conv_1"
    assert queued["storeId"] == "mem_store_1"
    assert queued["attributes"] == {"route": FRIEND_HANDOFF, "reason": "They asked"}
    assert tool.to_openai_agents_sdk_tool().name == FRIEND_TOOL
