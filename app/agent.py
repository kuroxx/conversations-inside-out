import logging

from agents import Agent as SDKAgent
from agents import OpenAIResponsesModel, Runner, set_tracing_disabled
from openai import AsyncOpenAI
from pydantic import BaseModel
from tac.adapters.prompt_builder import MemoryPromptBuilder
from tac.models.session import ConversationSession
from tac.models.tac import TACMemoryResponse
from tac.tools import TACTool

from app.config import load_prompt
from app.friend_call import CALL_FRIEND, OFFER_FRIEND

logger = logging.getLogger(__name__)

# Conversations carry customer messages, so keep them out of OpenAI's trace dashboard.
set_tracing_disabled(True)

INSTRUCTIONS = load_prompt("agent")
MAX_TOOL_ROUNDS = 3
FALLBACK_REPLY = "Sorry, I lost my train of thought for a second. Could you say that again?"


class AgentTurn(BaseModel):
    reply: str
    name: str | None = None


class Agent:
    def __init__(self, client: AsyncOpenAI, model: str, history_turns: int) -> None:
        self._model = OpenAIResponsesModel(model=model, openai_client=client)
        self._history_turns = history_turns
        self._history: dict[str, list[dict[str, str]]] = {}

    def forget(self, conversation_id: str) -> None:
        self._history.pop(conversation_id, None)

    async def reply(
        self,
        message: str,
        session: ConversationSession,
        memory: TACMemoryResponse | None,
        *,
        handoff_tool: TACTool | None = None,
        offer_friend: bool = False,
    ) -> AgentTurn:
        history = self._history.setdefault(session.conversation_id, [])
        history.append({"role": "user", "content": message})
        del history[: -self._history_turns]

        instructions = [INSTRUCTIONS]
        if handoff_tool:
            instructions.append(CALL_FRIEND)
        if offer_friend:
            instructions.append(OFFER_FRIEND)

        agent = SDKAgent(
            name="Memory Agent",
            instructions=MemoryPromptBuilder.compose("\n\n".join(instructions), memory, session),
            model=self._model,
            tools=[handoff_tool.to_openai_agents_sdk_tool()] if handoff_tool else [],
            output_type=AgentTurn,
        )
        try:
            result = await Runner.run(agent, list(history), max_turns=MAX_TOOL_ROUNDS)
        except Exception:
            logger.exception("Agent reply failed for %s", session.conversation_id)
            return AgentTurn(reply=FALLBACK_REPLY)

        turn = result.final_output_as(AgentTurn)
        turn.reply = turn.reply.strip() or FALLBACK_REPLY
        history.append({"role": "assistant", "content": turn.reply})
        return turn
