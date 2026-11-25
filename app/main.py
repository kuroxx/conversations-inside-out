"""App factory: wires Twilio, the lifecycle and the wall together."""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from openai import AsyncOpenAI
from tac import TAC, TACConfig
from tac.server import TACFastAPIServer

from app import api
from app.agent import Agent
from app.balls.events import EventBus
from app.balls.service import LifecycleService
from app.balls.store import BallStore
from app.config import STATIC_DIR, Settings, get_settings
from app.examples import ExampleRunner, Pacing
from app.friend_call import Escalation, build_handoff_router
from app.twilio.agent_connect import TwilioIntegration
from app.twilio.intelligence import build_intelligence_router
from app.twilio.memory import TwilioMemory
from app.twilio.orchestrator import build_lifecycle_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    await app.state.store.load()
    await app.state.examples.resume()
    yield
    await app.state.examples.shutdown()
    await app.state.lifecycle.shutdown()
    await app.state.store.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    tac = TAC(config=TACConfig.from_env())
    if tac.conversation_memory_client is None:
        raise RuntimeError("TWILIO_CONVERSATION_CONFIGURATION_ID must link a Memory Store")

    openai_client = AsyncOpenAI(api_key=settings.openai_api_key)
    memory = TwilioMemory(
        tac.conversation_memory_client,
        api_key=tac.config.api_key,
        api_secret=tac.config.api_secret,
    )
    store = BallStore(settings.db_path)
    bus = EventBus()
    lifecycle = LifecycleService(
        store,
        bus,
        memory,
        smoothing=settings.emotion_smoothing,
        poll_schedule=settings.memory_poll_schedule,
    )
    agent = Agent(openai_client, settings.openai_model, settings.history_turns)

    app = FastAPI(title="Conversations Inside Out", lifespan=lifespan)
    app.state.settings = settings
    app.state.store = store
    app.state.bus = bus
    app.state.lifecycle = lifecycle
    app.state.memory = memory
    app.state.examples = ExampleRunner(
        store,
        lifecycle,
        Pacing(
            inactive_after=settings.inactive_timeout_minutes * 60,
            closed_after=settings.closed_timeout_minutes * 60,
        ),
    )
    escalation = (
        Escalation(
            friend_number=settings.friend_phone_number,
            threshold=settings.escalation_threshold,
            min_messages=settings.escalation_min_messages,
        )
        if settings.friend_phone_number
        else None
    )
    twilio = TwilioIntegration(tac, agent, lifecycle, memory, escalation=escalation)
    app.state.closer = twilio

    # Adds TAC's own routes: /webhook, /twiml, /ws and the voice callbacks.
    TACFastAPIServer(
        tac=tac,
        voice_channel=twilio.voice_channel,
        messaging_channels=[twilio.sms_channel],
        app=app,
    )
    app.include_router(
        build_lifecycle_router(
            lifecycle,
            auth_token=tac.config.auth_token,
            configuration_id=tac.config.conversation_configuration_id,
        )
    )
    app.include_router(
        build_intelligence_router(
            lifecycle,
            auth_token=tac.config.auth_token,
            emotion_operator_id=settings.twilio_emotion_operator_id,
            trajectory_operator_id=settings.twilio_trajectory_operator_id,
            topics_operator_id=settings.twilio_topics_operator_id,
        )
    )
    if escalation is not None:
        app.include_router(
            build_handoff_router(
                auth_token=tac.config.auth_token,
                friend_number=escalation.friend_number,
                caller_id=tac.config.phone_number,
                on_relay_end=twilio.voice_channel.handle_twilio_provider_callback,
            )
        )
    app.include_router(api.router)
    # Mounted last so the routes above take precedence over static files.
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    logger.info("Conversations Inside Out ready")
    return app


def run() -> None:
    load_dotenv()  # TAC reads TWILIO_* straight from os.environ
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = get_settings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    run()
