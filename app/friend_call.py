"""Call a friend: a caller can ask for one, or is offered one when they turn sad or anxious.

The agent's `call_friend` tool ends the ConversationRelay session; our `<Connect action>` callback
then dials the friend.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import APIRouter, Depends, Request, Response
from pydantic import ValidationError
from tac import TAC
from tac.models.handoff import HandoffPayload, PendingHandoffData
from tac.models.session import ConversationSession
from tac.server.signature_validation import build_http_signature_dependency
from tac.tools import TACTool
from tac.tools.base import function_tool
from tac.tools.handoff import build_handoff_payload
from twilio.twiml.voice_response import VoiceResponse

from app.balls.emotions import Emotion
from app.balls.models import Ball

FRIEND_HANDOFF = "friend-handoff"  # `route` in the handoff payload's attributes
FRIEND_TOOL = "call_friend"
# Only added when a call can actually be handed off, so the agent never promises one it can't make.
CALL_FRIEND = (
    "On this phone call you can connect them with a friend. Use the `call_friend` tool when their "
    "latest message asks to talk to a friend, or clearly says yes after you offered, and say "
    "goodbye in your reply. If they say no, carry on and don't offer again. You never know the "
    "friend's number."
)
OFFER_FRIEND = (
    "They sound sad or anxious. In this reply, gently ask whether they'd like you to connect "
    "them with a friend on the phone right now. Don't use the `call_friend` tool until they agree."
)
FRIEND_UNAVAILABLE = (
    "Sorry, I couldn't reach your friend just now. Take care of yourself, and call back any time."
)
# DialCallStatus values for a call the friend picked up; anything else means they couldn't.
FRIEND_ANSWERED = frozenset({"completed", "answered"})


@dataclass(frozen=True)
class Escalation:
    friend_number: str
    threshold: float
    min_messages: int


def needs_escalation(ball: Ball, *, threshold: float, min_messages: int) -> bool:
    if not ball.on_call or ball.escalation is not None or len(ball.timeline) < min_messages:
        return False
    low = ball.emotion.get(Emotion.SADNESS, 0.0) + ball.emotion.get(Emotion.ANXIETY, 0.0)
    return low >= threshold


def friend_handoff_tool(tac: TAC, session: ConversationSession) -> TACTool:
    """Queues the payload that ends the relay; TAC's own handoff tool would also set the
    conversation INACTIVE and clear its callbacks, which stops the wall hearing it close."""

    async def call_friend(reason: str) -> dict[str, str]:
        payload = build_handoff_payload(
            session,
            tac.conversation_memory_client.store_id,
            {"route": FRIEND_HANDOFF, "reason": reason},
        )
        session.pending_handoff_data = PendingHandoffData(
            handoff_data=payload.model_dump_json(by_alias=True)
        )
        return {"status": "handoff_initiated"}

    return function_tool(
        name=FRIEND_TOOL,
        description=(
            "Connect the caller with a friend on the phone. Only use this when they ask for it "
            "or agree to it."
        ),
    )(call_friend)


def handoff_route(form: dict[str, str]) -> str | None:
    """The `route` in TAC's handoff payload, which ConversationRelay posts as HandoffData.

    Not `reason`: the handoff tool lets the model set that.
    """
    try:
        payload = HandoffPayload.model_validate_json(form.get("HandoffData") or "")
    except ValidationError:
        return None
    return payload.attributes.get("route")


def build_handoff_router(
    *,
    auth_token: str,
    friend_number: str,
    caller_id: str,
    on_relay_end: Callable[[dict[str, str]], Awaitable[None]],
) -> APIRouter:
    """Replaces TAC's action callback: dial the friend if the agent handed off, else hang up."""
    router = APIRouter(prefix="/voice", tags=["webhooks"])
    signature = build_http_signature_dependency(auth_token)

    @router.post("/after-relay", dependencies=[Depends(signature)])
    async def after_relay(request: Request) -> Response:
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        await on_relay_end(form)
        twiml = VoiceResponse()
        if handoff_route(form) == FRIEND_HANDOFF:
            twiml.dial(friend_number, action="/voice/after-dial", caller_id=caller_id)
        return Response(content=str(twiml), media_type="application/xml")

    @router.post("/after-dial", dependencies=[Depends(signature)])
    async def after_dial(request: Request) -> Response:
        # Orchestrator closed the AI conversation when the relay ended: no agent to go back to.
        twiml = VoiceResponse()
        if (await request.form()).get("DialCallStatus") not in FRIEND_ANSWERED:
            twiml.say(FRIEND_UNAVAILABLE)
        return Response(content=str(twiml), media_type="application/xml")

    return router
