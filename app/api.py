"""The wall's HTTP and WebSocket API: ball snapshots, live events, recall and presenter controls."""

import asyncio
import io
import logging

import segno
from fastapi import APIRouter, HTTPException, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from app.balls.emotions import LABELS, PALETTE, Emotion
from app.balls.events import EventType, WallEvent
from app.balls.models import BallStatus, Person, PublicBall
from app.dependencies import (
    BusDep,
    CloserDep,
    ExamplesDep,
    LifecycleDep,
    MemoryDep,
    SettingsDep,
    StoreDep,
)

logger = logging.getLogger(__name__)

RECALL_LIMIT = 3

router = APIRouter()


class RecallRequest(BaseModel):
    ball_id: str  # any ball of the person; stands in for their profile, which the wall never sees
    query: str | None = Field(default=None, max_length=1024)


class ExampleRequest(BaseModel):
    same_person_as: str | None = None  # a ball id: the example is that person coming back


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/api/config")
async def wall_config(settings: SettingsDep) -> dict:
    return {
        "phone_number": settings.twilio_phone_number,
        "inactive_timeout_minutes": settings.inactive_timeout_minutes,
        "closed_timeout_minutes": settings.closed_timeout_minutes,
        "emotions": [{"id": e.value, "label": LABELS[e], "color": PALETTE[e]} for e in Emotion],
    }


@router.get("/api/qr.svg")
async def wall_qr(settings: SettingsDep) -> Response:
    code = segno.make(f"sms:{settings.twilio_phone_number}", error="m")
    svg = io.BytesIO()
    code.save(svg, kind="svg", scale=8, border=2, dark="#07060d", light="#ffffff")
    return Response(svg.getvalue(), media_type="image/svg+xml")


@router.get("/api/balls")
async def list_balls(store: StoreDep) -> list[PublicBall]:
    return store.all()


@router.get("/api/balls/{ball_id}")
async def get_ball(ball_id: str, store: StoreDep) -> PublicBall:
    ball = store.get(ball_id)
    if ball is None:
        raise HTTPException(status_code=404, detail="Ball not found")
    return ball


@router.post("/api/balls/{ball_id}/refresh")
async def refresh_ball(ball_id: str, lifecycle: LifecycleDep) -> PublicBall:
    ball = await lifecycle.refresh_memory(ball_id)
    if ball is None:
        raise HTTPException(status_code=404, detail="Ball not found")
    return ball


@router.post("/api/close-all")
async def close_all(store: StoreDep, examples: ExamplesDep, closer: CloserDep) -> dict:
    """Real conversations close through Orchestrator, examples locally."""
    open_balls = [b for b in store.all() if b.status in (BallStatus.ACTIVE, BallStatus.INACTIVE)]

    async def close(ball_id: str, example: bool) -> None:
        if example:
            await examples.seal(ball_id)
        else:
            await closer.close_conversation(ball_id)

    results = await asyncio.gather(
        *(close(b.id, b.example) for b in open_balls), return_exceptions=True
    )
    failed = []
    for ball, result in zip(open_balls, results, strict=True):
        if isinstance(result, Exception):
            logger.error("Couldn't close %s: %s", ball.id, result)
            failed.append(ball.id)
    return {"closed": len(open_balls) - len(failed), "failed": failed}


@router.websocket("/ws/wall")
async def wall_stream(websocket: WebSocket, bus: BusDep, store: StoreDep) -> None:
    await websocket.accept()
    async with bus.subscribe() as queue:
        snapshot = WallEvent(
            type=EventType.SNAPSHOT, data={"balls": [b.public() for b in store.all()]}
        )
        try:
            await websocket.send_text(snapshot.model_dump_json())
            while True:
                event = await queue.get()
                await websocket.send_text(event.model_dump_json())
        except WebSocketDisconnect:
            pass


@router.get("/api/people")
async def find_people(name: str, store: StoreDep) -> list[Person]:
    """Find a person on the wall by name."""
    needle = name.strip().lower()
    if not needle:
        return []
    return [
        Person(
            ball_id=latest.id,
            label=latest.label,
            conversations=count,
            last_seen=latest.updated_at,
            emotion=latest.emotion,
        )
        for latest, count in store.people()
        if needle in latest.label.lower()
    ]


@router.post("/api/recall")
async def recall(request: RecallRequest, store: StoreDep, memory: MemoryDep) -> dict:
    """Ask Conversation Memory for a person's top memories."""
    ball = store.get(request.ball_id)
    if ball is None or not ball.profile_id:
        raise HTTPException(status_code=404, detail="Person not found")
    query = (request.query or "").strip() or None
    memories = await memory.recall(ball.profile_id, query, RECALL_LIMIT)
    return {"label": ball.label, "query": query, "memories": memories}


@router.get("/api/examples")
async def count_examples(examples: ExamplesDep) -> dict:
    return {"count": examples.count()}


@router.delete("/api/examples")
async def clear_examples(examples: ExamplesDep) -> dict:
    """Real conversations stay."""
    return {"cleared": await examples.clear()}


@router.post("/api/examples", status_code=201)
async def add_example(request: ExampleRequest, examples: ExamplesDep) -> PublicBall:
    """The example plays out a scripted conversation on its own."""
    try:
        ball = await examples.add(same_person_as=request.same_person_as)
    except LookupError:
        raise HTTPException(status_code=404, detail="Ball not found") from None
    return ball
