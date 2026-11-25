"""Conversation Intelligence's rule execution webhook: emotions, mood trajectory, topics."""

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from tac.server.signature_validation import build_http_signature_dependency

from app.balls.emotions import EmotionResult
from app.balls.insights import TopicsResult, TrajectoryResult
from app.balls.service import LifecycleService

logger = logging.getLogger(__name__)


class OperatorRef(BaseModel):
    id: str


class Trigger(BaseModel):
    on: str
    timestamp: datetime | None = None


class CommunicationRange(BaseModel):
    first: str | None = None
    last: str | None = None


class ExecutionDetails(BaseModel):
    model_config = ConfigDict(extra="ignore")

    trigger: Trigger | None = None
    communications: CommunicationRange | None = None


class OperatorResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    operator: OperatorRef
    result: dict[str, Any] = Field(default_factory=dict)
    execution_details: ExecutionDetails = Field(
        default_factory=ExecutionDetails, alias="executionDetails"
    )


class RuleExecution(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    conversation_id: str = Field(alias="conversationId")
    operator_results: list[OperatorResult] = Field(default_factory=list, alias="operatorResults")


def emotion_updates(
    execution: RuleExecution, emotion_operator_id: str
) -> list[tuple[EmotionResult, OperatorResult]]:
    updates = []
    for operator_result in execution.operator_results:
        if operator_result.operator.id != emotion_operator_id:
            continue
        try:
            emotion = EmotionResult.model_validate(operator_result.result)
        except ValidationError:
            logger.warning("Unreadable emotion result for %s", execution.conversation_id)
            continue
        # The rule runs on every communication; an agent reply says nothing new about the person.
        if emotion.latest_speaker == "USER":
            updates.append((emotion, operator_result))
    return updates


def parse_result[T: BaseModel](
    model: type[T], operator_result: OperatorResult, conversation_id: str
) -> T | None:
    try:
        return model.model_validate(operator_result.result)
    except ValidationError:
        logger.warning("Unreadable %s result for %s", model.__name__, conversation_id)
        return None


def build_intelligence_router(
    lifecycle: LifecycleService,
    *,
    auth_token: str,
    emotion_operator_id: str,
    trajectory_operator_id: str | None = None,
    topics_operator_id: str | None = None,
) -> APIRouter:
    """Twilio posts one rule execution per trigger, with the results of that rule's operators."""
    router = APIRouter(prefix="/webhooks", tags=["webhooks"])
    signature = build_http_signature_dependency(auth_token)

    @router.post("/intelligence", dependencies=[Depends(signature)])
    async def intelligence_webhook(execution: RuleExecution) -> dict[str, str]:
        for emotion, operator_result in emotion_updates(execution, emotion_operator_id):
            details = operator_result.execution_details
            await lifecycle.record_emotion(
                execution.conversation_id,
                emotion.as_scores(),
                at=details.trigger.timestamp if details.trigger else None,
                communication_id=details.communications.last if details.communications else None,
            )
        for operator_result in execution.operator_results:
            operator_id = operator_result.operator.id
            details = operator_result.execution_details
            if trajectory_operator_id and operator_id == trajectory_operator_id:
                trajectory = parse_result(
                    TrajectoryResult, operator_result, execution.conversation_id
                )
                if trajectory:
                    await lifecycle.record_trajectory(
                        execution.conversation_id,
                        trajectory.trajectory,
                        at=details.trigger.timestamp if details.trigger else None,
                        communication_id=(
                            details.communications.last if details.communications else None
                        ),
                    )
            elif topics_operator_id and operator_id == topics_operator_id:
                topics = parse_result(TopicsResult, operator_result, execution.conversation_id)
                if topics:
                    await lifecycle.record_topics(execution.conversation_id, topics.topics)
        return {"status": "ok"}

    return router
