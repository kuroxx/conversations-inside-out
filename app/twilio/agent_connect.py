"""Agent Connect's SMS and voice channels: each message goes on the wall, then the agent replies."""

import logging
from collections.abc import Coroutine
from typing import Any

from tac import TAC
from tac.channels.sms import SMSChannel, SMSChannelConfig
from tac.channels.voice import ConversationRelayProviderConfig, VoiceChannel
from tac.models.session import ConversationSession
from tac.models.tac import TACMemoryResponse
from tac.models.voice import CallStatusEvent, VoiceTwiMLOptionsConversationRelay

from app.agent import Agent
from app.balls.models import Ball, clean_name
from app.balls.service import LifecycleService
from app.friend_call import Escalation, friend_handoff_tool, needs_escalation
from app.twilio.memory import TwilioMemory, first_name

logger = logging.getLogger(__name__)

# Twilio's status callback reports only these terminal statuses by default.
CALL_ENDED_STATUSES = frozenset({"completed", "busy", "no-answer", "failed", "canceled"})


class TwilioIntegration:
    def __init__(
        self,
        tac: TAC,
        agent: Agent,
        lifecycle: LifecycleService,
        memory: TwilioMemory,
        *,
        escalation: Escalation | None = None,
    ) -> None:
        self.tac = tac
        self._lifecycle = lifecycle
        self.replies = ReplyHandler(agent, lifecycle, memory, escalation, tac)

        self.sms_channel = SMSChannel(self.tac, config=SMSChannelConfig(memory_mode="always"))
        voice_config = ConversationRelayProviderConfig(memory_mode="once")
        if escalation is not None:
            # Our action callback, so a handed-off call is dialled to the friend, not hung up.
            voice_config.default_twiml_options = VoiceTwiMLOptionsConversationRelay(
                welcome_greeting="Hi, it's Riley. How's it going?",
                voice="MzqUf1HbJ8UmQ0wUsx2p",
                action_url=f"https://{tac.config.voice_public_domain}/voice/after-relay",
            )
        self.voice_channel = VoiceChannel(self.tac, config=voice_config)
        self.tac.on_message_ready(self.replies)
        self.tac.on_conversation_ended(lambda session: self.replies.forget(session.conversation_id))
        # Hang-ups arrive as the number's call status callback.
        self.voice_channel.on_call_status(self._on_call_status)

    async def _on_call_status(self, event: CallStatusEvent) -> None:
        if event.call_status not in CALL_ENDED_STATUSES:
            return
        # Orchestrated sessions stay registered until the conversation closes, so this finds it.
        session = self.voice_channel.get_conversation_session_by_call_sid(event.call_sid)
        if session is None:
            return
        ball = await self._lifecycle.call_ended(session.conversation_id)
        if ball is not None:
            return
        # Nobody spoke, so Orchestrator never starts the timeout clock: close it ourselves.
        try:
            await self.close_conversation(session.conversation_id)
            logger.info("Closed silent call conversation %s", session.conversation_id)
        except Exception:
            logger.exception("Failed to close silent conversation %s", session.conversation_id)

    async def close_conversation(self, conversation_id: str) -> None:
        """Close now instead of waiting for Orchestrator's timeouts."""
        client = self.tac.conversation_orchestrator_client
        if client is None:
            raise RuntimeError("Conversation Orchestrator isn't configured")
        await client.update_conversation(conversation_id, status="CLOSED")
        await self._lifecycle.apply_status(conversation_id, "CLOSED")


class ReplyHandler:
    """TAC's message callback: put the message on the wall, then reply as the agent."""

    def __init__(
        self,
        agent: Agent,
        lifecycle: LifecycleService,
        memory: TwilioMemory,
        escalation: Escalation | None = None,
        tac: TAC | None = None,
    ) -> None:
        self._tac = tac
        self._agent = agent
        self._lifecycle = lifecycle
        self._memory = memory
        self._escalation = escalation
        self._names: dict[str, str | None] = {}  # conversation id → first name on the profile

    async def __call__(
        self, message: str, session: ConversationSession, memory: TACMemoryResponse | None
    ) -> str:
        conversation_id = session.conversation_id
        known = await self._known_name(session)
        ball = await self._update_wall(
            self._lifecycle.record_message(
                conversation_id,
                channel=session.channel,
                address=session.author_info.address if session.author_info else None,
                profile_id=session.profile_id,
                name=known,
            ),
            conversation_id,
        )
        esc = self._escalation
        # Only a voice session can hand off: TAC sends the handoff over ConversationRelay.
        can_call = esc is not None and session.channel == "VOICE"
        offer = (
            can_call
            and ball is not None
            and needs_escalation(ball, threshold=esc.threshold, min_messages=esc.min_messages)
        )
        if offer:
            await self._update_wall(
                self._lifecycle.mark_escalation(conversation_id, "offered"), conversation_id
            )
        turn = await self._agent.reply(
            message,
            session,
            memory,
            handoff_tool=friend_handoff_tool(self._tac, session) if can_call else None,
            offer_friend=offer,
        )
        if can_call and session.pending_handoff_data is not None:
            # The tool queued it: TAC sends it as ConversationRelay's end message after the reply.
            await self._update_wall(
                self._lifecycle.mark_escalation(conversation_id, "accepted"), conversation_id
            )
        name = clean_name(turn.name)
        if name and name != known:
            self._names[conversation_id] = name
            await self._update_wall(
                self._lifecycle.set_name(conversation_id, name), conversation_id
            )
            if session.profile_id:
                try:
                    await self._memory.save_first_name(session.profile_id, name)
                except Exception:
                    logger.exception("Saving the first name failed for %s", conversation_id)
        return turn.reply

    def forget(self, conversation_id: str) -> None:
        self._names.pop(conversation_id, None)
        self._agent.forget(conversation_id)

    async def _update_wall(
        self, update: Coroutine[Any, Any, Ball | None], conversation_id: str
    ) -> Ball | None:
        """The wall is secondary: if updating it fails, log it and still reply to the person."""
        try:
            return await update
        except Exception:
            logger.exception("Wall update failed for %s; replying anyway", conversation_id)
            return None

    async def _known_name(self, session: ConversationSession) -> str | None:
        """Looked up once per conversation."""
        if session.conversation_id in self._names:
            return self._names[session.conversation_id]
        name = first_name(session.profile)
        if name is None and session.profile_id:
            try:
                name = await self._memory.first_name(session.profile_id)
            except Exception:
                logger.exception("Profile lookup failed for %s", session.conversation_id)
        self._names[session.conversation_id] = name
        return name
