import asyncio
import hashlib
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import segno
from fastapi import FastAPI
from twilio.request_validator import RequestValidator

from app.balls.emotions import Emotion
from app.balls.events import EventBus
from app.balls.models import MemorySnapshot
from app.balls.service import LifecycleService
from app.balls.store import BallStore
from app.friend_call import FRIEND_HANDOFF, FRIEND_UNAVAILABLE, build_handoff_router
from app.twilio.intelligence import build_intelligence_router
from app.twilio.memory import TwilioMemory
from app.twilio.orchestrator import build_lifecycle_router
from tests.conftest import FakeMemory, Recorder, settle

MAYA = "+14155550142"


def _qr_svg(content: str) -> bytes:
    out = io.BytesIO()
    segno.make(content, error="m").save(
        out, kind="svg", scale=8, border=2, dark="#07060d", light="#ffffff"
    )
    return out.getvalue()


async def test_qr_code_is_an_svg(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/qr.svg")
    assert response.headers["content-type"] == "image/svg+xml"
    assert b"<svg" in response.content
    assert response.content == _qr_svg("tel:+15555550100")


async def test_config(client: httpx.AsyncClient) -> None:
    config = (await client.get("/api/config")).json()
    assert len(config["emotions"]) == 9
    assert config["phone_number"] == "+15555550100"
    assert config["emotions"][0] == {"id": "joy", "label": "Joy", "color": "#FFD23F"}


async def test_index_is_served(client: httpx.AsyncClient) -> None:
    response = await client.get("/")
    assert response.status_code == 200
    assert "Conversations Inside Out" in response.text


async def test_balls_api_follows_lifecycle(client: httpx.AsyncClient) -> None:
    lifecycle = client.app.state.lifecycle
    await lifecycle.record_message("conv_1", channel="SMS", address=MAYA, profile_id="p1")
    await settle()
    ball = (await client.get("/api/balls/conv_1")).json()
    assert ball["label"] == "Stranger 1"
    assert ball["status"] == "active"
    assert "person_key" not in ball and "profile_id" not in ball

    await lifecycle.apply_status("conv_1", "CLOSED")
    await settle()
    sealed = (await client.get("/api/balls/conv_1")).json()
    assert sealed["status"] == "sealed"
    assert sealed["memories"] == ["Loves dogs"]

    await lifecycle.record_message("conv_2", channel="VOICE", address=MAYA, profile_id="p1")
    balls = (await client.get("/api/balls")).json()
    assert [b["id"] for b in balls] == ["conv_1", "conv_2"]
    assert balls[1]["previous_ball_id"] == "conv_1"


async def test_unknown_ball_is_404(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/balls/nope")).status_code == 404


def _lifecycle_app() -> tuple[FastAPI, LifecycleService]:
    service = LifecycleService(
        BallStore(None),
        EventBus(),
        FakeMemory(MemorySnapshot()),
        smoothing=0.5,
        poll_schedule=[0.01],
    )
    app = FastAPI()
    app.include_router(
        build_lifecycle_router(service, auth_token="secret", configuration_id="conv_cfg")
    )
    app.include_router(
        build_intelligence_router(
            service,
            auth_token="secret",
            emotion_operator_id="intelligence_operator_emotions",
            trajectory_operator_id="intelligence_operator_trajectory",
            topics_operator_id="intelligence_operator_topics",
        )
    )
    return app, service


def _signed(body: dict, path: str = "/webhooks/lifecycle") -> tuple[str, bytes, dict[str, str]]:
    raw = json.dumps(body).encode()
    url = f"http://test{path}?bodySHA256={hashlib.sha256(raw).hexdigest()}"
    signature = RequestValidator("secret").compute_signature(url, {})
    return url, raw, {"X-Twilio-Signature": signature, "Content-Type": "application/json"}


async def test_lifecycle_webhook_rejects_unsigned_requests() -> None:
    app, _ = _lifecycle_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.post("/webhooks/lifecycle", json={"eventType": "CONVERSATION_UPDATED"})
    assert response.status_code == 403


async def test_lifecycle_webhook_applies_status() -> None:
    app, service = _lifecycle_app()
    await service.record_message("conv_1", channel="SMS", address=MAYA, profile_id="p1")
    event = {
        "eventType": "CONVERSATION_UPDATED",
        "data": {"id": "conv_1", "status": "INACTIVE", "configurationId": "conv_cfg"},
    }
    url, raw, headers = _signed(event)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.post(url, content=raw, headers=headers)
    assert response.json() == {"status": "ok"}
    await settle()
    assert service._store.get("conv_1").status.value == "inactive"

    other = {**event, "data": {**event["data"], "configurationId": "someone_else"}}
    url, raw, headers = _signed(other)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.post(url, content=raw, headers=headers)
    assert response.json() == {"status": "ignored"}
    await service.shutdown()


async def test_lifecycle_webhook_failure_returns_an_error() -> None:
    app, service = _lifecycle_app()

    async def broken(*args, **kwargs) -> None:  # noqa: ANN002, ANN003
        raise RuntimeError("database is locked")

    service.apply_status = broken  # type: ignore[method-assign]
    event = {
        "eventType": "CONVERSATION_UPDATED",
        "data": {"id": "conv_1", "status": "CLOSED", "configurationId": "conv_cfg"},
    }
    url, raw, headers = _signed(event)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as c:
        assert (await c.post(url, content=raw, headers=headers)).status_code == 500


def _rule_execution(
    speaker: str, communication: str, operator: str = "intelligence_operator_emotions"
) -> dict:
    scores = {e.value: 0.0 for e in Emotion}
    return {
        "accountId": "AC123",
        "conversationId": "conv_1",
        "intelligenceConfiguration": {"id": "intelligence_configuration_1", "version": 1},
        "operatorResults": [
            {
                "id": "intelligence_operatorresult_1",
                "operator": {"id": operator, "displayName": "emotions", "version": 1},
                "outputFormat": "JSON",
                "result": {"latest_speaker": speaker, **scores, "anger": 0.8},
                "executionDetails": {
                    "trigger": {
                        "on": "COMMUNICATION",
                        "timestamp": "2026-11-18T15:04:22.314081227Z",
                    },
                    "communications": {"first": "conv_communication_0", "last": communication},
                    "participants": [],
                },
            }
        ],
    }


async def _post_execution(app: FastAPI, body: dict) -> httpx.Response:
    url, raw, headers = _signed(body, "/webhooks/intelligence")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.post(url, content=raw, headers=headers)
    await settle()
    return response


async def test_intelligence_webhook_rejects_unsigned_requests() -> None:
    app, _ = _lifecycle_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.post("/webhooks/intelligence", json=_rule_execution("USER", "c1"))
    assert response.status_code == 403


async def test_intelligence_webhook_scores_user_messages_only() -> None:
    app, service = _lifecycle_app()
    await service.record_message("conv_1", channel="VOICE", address=MAYA, profile_id="p1")

    response = await _post_execution(app, _rule_execution("USER", "conv_communication_1"))
    assert response.json() == {"status": "ok"}
    ball = service._store.get("conv_1")
    assert [(p.channel, p.communication_id) for p in ball.timeline] == [
        ("VOICE", "conv_communication_1")
    ]
    assert ball.emotion[Emotion.ANGER] == 1
    assert ball.timeline[0].at.year == 2026

    await _post_execution(app, _rule_execution("AGENT", "conv_communication_2"))
    await _post_execution(app, _rule_execution("USER", "conv_communication_3", "other_op"))
    await _post_execution(
        app,
        {
            "conversationId": "conv_1",
            "operatorResults": [
                {"operator": {"id": "intelligence_operator_emotions"}, "result": {"joy": "lots"}}
            ],
        },
    )
    assert len(service._store.get("conv_1").timeline) == 1
    await service.shutdown()


async def test_close_all_closes_every_open_conversation(client: httpx.AsyncClient) -> None:
    lifecycle, store = client.app.state.lifecycle, client.app.state.store
    await lifecycle.record_message("conv_open", channel="SMS", address=MAYA, profile_id="p1")
    await lifecycle.record_message("conv_quiet", channel="SMS", address="+1415", profile_id="p2")
    await lifecycle.apply_status("conv_quiet", "INACTIVE")
    await lifecycle.record_message("conv_done", channel="SMS", address="+1416", profile_id="p3")
    await lifecycle.apply_status("conv_done", "CLOSED")
    await settle()
    example = (await client.post("/api/examples", json={})).json()

    response = await client.post("/api/close-all")
    assert response.json() == {"closed": 3, "failed": []}
    await settle()

    assert sorted(client.app.state.closer.closed) == ["conv_open", "conv_quiet"]
    assert all(b.status.value == "sealed" for b in store.all())
    assert store.get(example["id"]).memories


async def test_close_all_reports_failures(client: httpx.AsyncClient) -> None:
    lifecycle = client.app.state.lifecycle
    await lifecycle.record_message("conv_1", channel="SMS", address=MAYA, profile_id="p1")
    await lifecycle.record_message("conv_2", channel="SMS", address="+1415", profile_id="p2")
    client.app.state.closer.fail = {"conv_2"}
    response = await client.post("/api/close-all")
    assert response.json() == {"closed": 1, "failed": ["conv_2"]}
    assert client.app.state.store.get("conv_2").status.value == "active"


async def _person(client: httpx.AsyncClient, conv: str, profile: str, name: str) -> None:
    lifecycle = client.app.state.lifecycle
    await lifecycle.record_message(conv, channel="SMS", address=None, profile_id=profile, name=name)


async def test_people_search_returns_one_entry_per_profile(client: httpx.AsyncClient) -> None:
    await _person(client, "conv_1", "p1", "Julio")
    await _person(client, "conv_2", "p2", "Julio")
    await _person(client, "conv_3", "p1", "Julio")
    await _person(client, "conv_4", "p3", "Mia")
    await client.post("/api/examples", json={})  # examples have no profile, so can't be recalled

    people = (await client.get("/api/people", params={"name": "jul"})).json()

    assert [(p["ball_id"], p["label"], p["conversations"]) for p in people] == [
        ("conv_3", "Julio", 2),  # most recently seen first
        ("conv_2", "Julio", 1),
    ]
    assert all("profile_id" not in p and "person_key" not in p for p in people)


async def test_people_search_needs_a_name(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/people", params={"name": " "})).json() == []


async def test_recall_returns_the_top_three_memories(client: httpx.AsyncClient) -> None:
    await _person(client, "conv_1", "p1", "Julio")

    response = await client.post("/api/recall", json={"ball_id": "conv_1", "query": " pets "})

    assert response.json() == {
        "label": "Julio",
        "query": "pets",
        "memories": ["Loves dogs", "Has a cat called Miso", "Plays piano"],
    }
    assert client.app.state.memory.calls == [("p1", "pets", 3)]


async def test_recall_without_a_query_asks_for_the_latest(client: httpx.AsyncClient) -> None:
    await _person(client, "conv_1", "p1", "Julio")

    response = await client.post("/api/recall", json={"ball_id": "conv_1", "query": ""})

    assert response.json()["query"] is None
    assert client.app.state.memory.calls == [("p1", None, 3)]


async def test_recall_needs_a_person_with_a_profile(client: httpx.AsyncClient) -> None:
    example = (await client.post("/api/examples", json={})).json()

    assert (await client.post("/api/recall", json={"ball_id": "nope"})).status_code == 404
    assert (await client.post("/api/recall", json={"ball_id": example["id"]})).status_code == 404


async def test_twilio_recall_asks_for_observations_only() -> None:
    calls = []

    class Client:
        async def retrieve_memory(self, **kwargs):  # noqa: ANN003, ANN202
            calls.append(kwargs)
            observations = [SimpleNamespace(content=f"memory {i}") for i in range(5)]
            return SimpleNamespace(observations=observations)

    memory = TwilioMemory(Client(), api_key="key", api_secret="secret")  # type: ignore[arg-type]

    assert await memory.recall("p1", "pets", 3) == ["memory 0", "memory 1", "memory 2"]
    assert calls == [
        {
            "profile_id": "p1",
            "query": "pets",
            "observations_limit": 3,
            "summaries_limit": 0,
            "communications_limit": 0,
        }
    ]


async def test_clear_examples_keeps_real_conversations(client: httpx.AsyncClient) -> None:
    await _person(client, "conv_1", "p1", "Julio")
    first = (await client.post("/api/examples", json={})).json()
    second = (await client.post("/api/examples", json={})).json()
    assert (await client.get("/api/examples")).json() == {"count": 2}
    recorder = Recorder(client.app.state.bus)

    assert (await client.delete("/api/examples")).json() == {"cleared": 2}

    await asyncio.sleep(0.5)  # longer than an example's whole script: nothing comes back
    assert [b["id"] for b in (await client.get("/api/balls")).json()] == ["conv_1"]
    assert (await client.get("/api/examples")).json() == {"count": 0}
    removed = [e for e in recorder.events if e.type == "balls.removed"]
    assert [sorted(e.data["ids"]) for e in removed] == [sorted([first["id"], second["id"]])]

    saved = BallStore(client.app.state.settings.db_path)
    await saved.load()
    assert [b.id for b in saved.all()] == ["conv_1"]
    await saved.close()


async def _after_relay(form: dict[str, str]) -> tuple[httpx.Response, list]:
    ended = []

    async def on_relay_end(payload: dict[str, str]) -> None:
        ended.append(payload)

    app = FastAPI()
    app.include_router(
        build_handoff_router(
            auth_token="secret",
            friend_number="+15555550199",
            caller_id="+15555550100",
            on_relay_end=on_relay_end,
        )
    )
    url = "http://test/voice/after-relay"
    headers = {"X-Twilio-Signature": RequestValidator("secret").compute_signature(url, form)}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.post(url, data=form, headers=headers)
    return response, ended


async def test_after_relay_dials_the_friend_on_handoff() -> None:
    handoff = json.dumps(
        {
            "conversationId": "conv_1",
            "storeId": "mem_store_1",
            "profileId": "",
            "attributes": {"route": FRIEND_HANDOFF},
        }
    )
    response, ended = await _after_relay({"CallSid": "CA1", "HandoffData": handoff})
    assert response.status_code == 200
    assert (
        '<Dial action="/voice/after-dial" callerId="+15555550100">+15555550199</Dial>'
        in response.text
    )
    assert ended[0]["CallSid"] == "CA1"


async def test_after_relay_hangs_up_otherwise() -> None:
    response, ended = await _after_relay({"CallSid": "CA1"})
    assert "<Dial" not in response.text
    assert len(ended) == 1


async def test_after_relay_ignores_unreadable_handoff_data() -> None:
    for data in ("not json", json.dumps({"routeCode": FRIEND_HANDOFF})):
        response, _ = await _after_relay({"CallSid": "CA1", "HandoffData": data})
        assert "<Dial" not in response.text


async def _after_dial(status: str) -> httpx.Response:
    app = FastAPI()
    app.include_router(
        build_handoff_router(
            auth_token="secret",
            friend_number="+15555550199",
            caller_id="+15555550100",
            on_relay_end=AsyncMock(),
        )
    )
    form = {"CallSid": "CA1", "DialCallStatus": status}
    url = "http://test/voice/after-dial"
    headers = {"X-Twilio-Signature": RequestValidator("secret").compute_signature(url, form)}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        return await c.post(url, data=form, headers=headers)


@pytest.mark.parametrize("status", ["no-answer", "busy", "failed", "canceled"])
async def test_after_dial_tells_the_caller_when_the_friend_cant_pick_up(status: str) -> None:
    response = await _after_dial(status)
    assert f"<Say>{FRIEND_UNAVAILABLE}</Say>" in response.text


async def test_after_dial_just_hangs_up_after_a_friend_call() -> None:
    response = await _after_dial("completed")
    assert "<Say" not in response.text


def _operator_execution(operator: str, result: dict, trigger: str, communication: str) -> dict:
    return {
        "conversationId": "conv_1",
        "operatorResults": [
            {
                "operator": {"id": operator},
                "result": result,
                "executionDetails": {
                    "trigger": {"on": trigger, "timestamp": "2026-11-25T10:00:00Z"},
                    "communications": {"first": "conv_communication_0", "last": communication},
                },
            }
        ],
    }


async def test_intelligence_webhook_records_trajectory_and_topics() -> None:
    app, service = _lifecycle_app()
    await service.record_message("conv_1", channel="VOICE", address=MAYA, profile_id="p1")

    for _ in range(2):  # Twilio may redeliver
        await _post_execution(
            app,
            _operator_execution(
                "intelligence_operator_trajectory",
                {"trajectory": "improving"},
                "COMMUNICATION",
                "conv_communication_6",
            ),
        )
    await _post_execution(
        app,
        _operator_execution(
            "intelligence_operator_topics",
            {"topics": ["Nerves before a talk", "meetup tonight"]},
            "CONVERSATION_END",
            "conv_communication_9",
        ),
    )
    ball = service._store.get("conv_1")
    assert [(p.label, p.communication_id) for p in ball.trajectory] == [
        ("improving", "conv_communication_6")
    ]
    assert ball.topics == ["nerves before a talk", "meetup tonight"]
    assert ball.timeline == []  # these aren't emotion scores

    await _post_execution(
        app,
        _operator_execution(
            "intelligence_operator_trajectory", {"trajectory": "sideways"}, "COMMUNICATION", "c7"
        ),
    )
    await _post_execution(
        app,
        _operator_execution(
            "intelligence_operator_topics", {"topics": "nerves"}, "CONVERSATION_END", "c8"
        ),
    )
    ball = service._store.get("conv_1")
    assert len(ball.trajectory) == 1 and len(ball.topics) == 2  # unreadable results are ignored
    await service.shutdown()
