"""Conversation Orchestrator's status callback: the clock that dims and seals the ball."""

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from tac.server.signature_validation import build_http_signature_dependency

from app.balls.models import ConversationStatus
from app.balls.service import LifecycleService


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    id: str
    status: ConversationStatus | None = None
    configuration_id: str | None = Field(default=None, alias="configurationId")


class OrchestratorEvent(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    event_type: str = Field(alias="eventType")
    data: dict[str, Any] = Field(default_factory=dict)


def build_lifecycle_router(
    lifecycle: LifecycleService,
    *,
    auth_token: str,
    configuration_id: str | None,
) -> APIRouter:
    """Second status callback next to TAC's /webhook, which only acts on CLOSED."""
    router = APIRouter(prefix="/webhooks", tags=["webhooks"])
    signature = build_http_signature_dependency(auth_token)

    @router.post("/lifecycle", dependencies=[Depends(signature)])
    async def lifecycle_webhook(event: OrchestratorEvent) -> dict[str, str]:
        if event.event_type != "CONVERSATION_UPDATED":
            return {"status": "ignored"}
        update = ConversationUpdate.model_validate(event.data)
        if configuration_id and update.configuration_id != configuration_id:
            return {"status": "ignored"}
        if update.status is None:
            return {"status": "ignored"}
        await lifecycle.apply_status(update.id, update.status)
        return {"status": "ok"}

    return router
