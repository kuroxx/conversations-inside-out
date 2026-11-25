"""Create or update the Twilio resources Conversations Inside Out needs.

First run (no TWILIO_CONVERSATION_CONFIGURATION_ID in .env):
    creates a Conversation Memory Store, the emotion, trajectory and topics Language Operators,
    a Conversation Intelligence Configuration and a Conversation Orchestrator Configuration,
    and writes their IDs to .env.

Later runs (the IDs are set): updates the operators and the Orchestrator configuration in
place. Run it again whenever the ngrok domain changes, so Twilio's callbacks point at the new
URL. The Intelligence Configuration is replaced instead: a PUT on a live one creates an
inactive version and its operators silently stop running.

Usage:
    uv run python -m scripts.setup --dry-run   # show what would be sent
    uv run python -m scripts.setup             # create or update
    uv run python -m scripts.setup --new       # create fresh resources even if IDs are set
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv, set_key
from twilio.base.exceptions import TwilioRestException

from app.balls.emotions import OPERATOR_PROMPT, operator_output_schema
from app.balls.insights import (
    TOPICS_PROMPT,
    TRAJECTORY_PROMPT,
    topics_output_schema,
    trajectory_output_schema,
)
from scripts.twilio_api import (
    IntelligenceApi,
    public_domain,
    required_env,
    resource_id,
    twilio_client,
    wait_for,
)

DISPLAY_NAME = "conversations-inside-out"
DESCRIPTION = "Conversations Inside Out: SMS and Voice conversations shown as memory balls"
CALLBACK_PATHS = ("/webhook", "/webhooks/lifecycle")
INTELLIGENCE_PATH = "/webhooks/intelligence"
# TAC's call status route (TWILIO_VOICE_CALL_EVENT_PATH + /status); the app learns of hang-ups here.
CALL_STATUS_PATH = "/twilio/call-events/status"
# The trajectory operator runs every few exchanges: this many communications, replies included.
TRAJECTORY_EVERY = 6


def operator_payload() -> dict[str, Any]:
    return {
        "displayName": f"{DISPLAY_NAME}-emotions",
        "description": "Scores the nine Inside Out emotions in the user's latest message",
        "prompt": OPERATOR_PROMPT,
        "outputFormat": "JSON",
        "outputSchema": operator_output_schema(),
    }


def trajectory_operator_payload() -> dict[str, Any]:
    return {
        "displayName": f"{DISPLAY_NAME}-trajectory",
        "description": "Whether the person's mood is improving, steady or worsening",
        "prompt": TRAJECTORY_PROMPT,
        "outputFormat": "JSON",
        "outputSchema": trajectory_output_schema(),
    }


def topics_operator_payload() -> dict[str, Any]:
    return {
        "displayName": f"{DISPLAY_NAME}-topics",
        "description": "Short topics a finished conversation was about",
        "prompt": TOPICS_PROMPT,
        "outputFormat": "JSON",
        "outputSchema": topics_output_schema(),
    }


# .env variable, label and payload for each operator the app reads results from.
OPERATORS = (
    ("TWILIO_EMOTION_OPERATOR_ID", "emotion", operator_payload),
    ("TWILIO_TRAJECTORY_OPERATOR_ID", "trajectory", trajectory_operator_payload),
    ("TWILIO_TOPICS_OPERATOR_ID", "topics", topics_operator_payload),
)


def intelligence_payload(
    *, domain: str, emotion_id: str, trajectory_id: str, topics_id: str
) -> dict[str, Any]:
    actions = [{"type": "WEBHOOK", "method": "POST", "url": f"https://{domain}{INTELLIGENCE_PATH}"}]
    return {
        "displayName": f"{DISPLAY_NAME}-intelligence",
        "description": DESCRIPTION,
        "rules": [
            {
                "operators": [{"id": emotion_id}],
                "triggers": [{"on": "COMMUNICATION", "parameters": {"count": 1}}],
                "actions": actions,
            },
            {
                "operators": [{"id": trajectory_id}],
                "triggers": [{"on": "COMMUNICATION", "parameters": {"count": TRAJECTORY_EVERY}}],
                "actions": actions,
            },
            {
                "operators": [{"id": topics_id}],
                "triggers": [{"on": "CONVERSATION_END"}],
                "actions": actions,
            },
        ],
    }


def configuration_payload(
    *,
    store_id: str,
    phone: str,
    domain: str,
    inactive: int,
    closed: int,
    existing: dict[str, Any] | None = None,
    intelligence_configuration_id: str | None = None,
    replaced_intelligence_id: str | None = None,
) -> dict[str, Any]:
    existing = existing or {}
    # Replace our callbacks (possibly on an old ngrok domain); keep anything else someone added.
    others = [
        cb
        for cb in existing.get("statusCallbacks") or []
        if not str(cb.get("url", "")).endswith(CALLBACK_PATHS)
    ]
    timeouts = {"inactive": inactive, "closed": closed}
    payload: dict[str, Any] = {
        "displayName": existing.get("displayName") or DISPLAY_NAME,
        "description": existing.get("description") or DESCRIPTION,
        "conversationGroupingType": "GROUP_BY_PROFILE",
        "memoryStoreId": store_id,
        "memoryExtractionEnabled": True,
        "channelSettings": {
            "SMS": {
                "captureRules": [{"from": "*", "to": phone}, {"from": phone, "to": "*"}],
                "statusTimeouts": timeouts,
            },
            # No timeouts: the conversation closes on hang-up, as Twilio recommends for voice.
            # Voice timers count from transcribed speech, so a quiet caller would go inactive.
            # No capture rules: Agent Connect ingests ConversationRelay voice itself, and
            # capturing it too would bill transcription twice.
            "VOICE": {"statusTimeouts": None},
        },
        "statusCallbacks": [
            *others,
            *({"url": f"https://{domain}{path}", "method": "POST"} for path in CALLBACK_PATHS),
        ],
    }
    linked = [
        linked_id
        for linked_id in existing.get("intelligenceConfigurationIds") or []
        if linked_id not in (replaced_intelligence_id, intelligence_configuration_id)
    ]
    if intelligence_configuration_id:
        linked.append(intelligence_configuration_id)
    if linked:
        payload["intelligenceConfigurationIds"] = linked
    return payload


def _create_store() -> str:
    from twilio.rest.memory.v1 import StoreList

    print("Creating Conversation Memory Store...")
    operation = twilio_client().memory.v1.stores.create(
        service_request=StoreList.ServiceRequest(
            {"displayName": f"{DISPLAY_NAME}-memory", "description": DESCRIPTION}
        )
    )
    store_id = resource_id(wait_for(operation.status_url, "Memory Store"), "Memory Store")
    print(f"  Created {store_id}")
    return store_id


def _create_configuration(payload: dict[str, Any]) -> str:
    from twilio.rest.conversations.v2 import ConfigurationList

    print("Creating Conversation Orchestrator Configuration...")
    operation = twilio_client().conversations.v2.configurations.create(
        create_configuration_request=ConfigurationList.CreateConfigurationRequest(payload)
    )
    result = wait_for(operation.status_url, "Conversation Configuration")
    configuration_id = resource_id(result, "Conversation Configuration")
    print(f"  Created {configuration_id}")
    return configuration_id


def _fetch_configuration(configuration_id: str) -> dict[str, Any]:
    current = twilio_client().conversations.v2.configurations(configuration_id).fetch()
    return {
        "displayName": current.display_name,
        "description": current.description,
        "memoryStoreId": current.memory_store_id,
        "statusCallbacks": current.status_callbacks,
        "intelligenceConfigurationIds": current.intelligence_configuration_ids,
    }


def _update_configuration(configuration_id: str, payload: dict[str, Any]) -> None:
    from twilio.rest.conversations.v2 import ConfigurationList

    print(f"Updating Conversation Orchestrator Configuration {configuration_id}...")
    operation = (
        twilio_client()
        .conversations.v2.configurations(configuration_id)
        .update(update_configuration_request=ConfigurationList.UpdateConfigurationRequest(payload))
    )
    if operation.status_url:
        wait_for(operation.status_url, "Configuration update")
    print("  Updated")


def _intelligence_payload(domain: str, ids: dict[str, str | None]) -> dict[str, Any]:
    return intelligence_payload(
        domain=domain,
        emotion_id=ids["TWILIO_EMOTION_OPERATOR_ID"] or "<new emotion operator>",
        trajectory_id=ids["TWILIO_TRAJECTORY_OPERATOR_ID"] or "<new trajectory operator>",
        topics_id=ids["TWILIO_TOPICS_OPERATOR_ID"] or "<new topics operator>",
    )


def _apply_intelligence(
    domain: str, operator_ids: dict[str, str | None], env_file: Path
) -> dict[str, str]:
    """Create or update the operators, then create a fresh Intelligence Configuration."""
    api = IntelligenceApi()
    ids: dict[str, str] = {}
    for env_name, label, payload in OPERATORS:
        operator_id = operator_ids[env_name]
        if operator_id:
            print(f"Updating {label} operator {operator_id}...")
            api.update_operator(operator_id, payload())
        else:
            print(f"Creating {label} operator...")
            operator_id = api.create_operator(payload())
            print(f"  Created {operator_id}")
            _write_env(env_file, {env_name: operator_id})
        ids[env_name] = operator_id
    print("Creating Conversation Intelligence Configuration...")
    intelligence_id = api.create_configuration(_intelligence_payload(domain, ids))
    print(f"  Created {intelligence_id}")
    return {**ids, "TWILIO_INTELLIGENCE_CONFIGURATION_ID": intelligence_id}


def _delete_intelligence(intelligence_id: str) -> None:
    print(f"Deleting replaced Intelligence Configuration {intelligence_id}...")
    try:
        IntelligenceApi().delete_configuration(intelligence_id)
        print("  Deleted")
    except RuntimeError as exc:
        print(f"  Couldn't delete it, remove it with scripts.cleanup: {exc}")


def point_number_at_app(phone: str, domain: str) -> None:
    """SMS needs nothing here: the Orchestrator configuration captures it."""
    numbers = twilio_client().incoming_phone_numbers.list(phone_number=phone, limit=1)
    if not numbers:
        raise RuntimeError(f"{phone} is not a phone number on this Twilio account")
    voice_url = f"https://{domain}/twiml"
    status_url = f"https://{domain}{CALL_STATUS_PATH}"
    numbers[0].update(
        voice_url=voice_url,
        voice_method="POST",
        status_callback=status_url,
        status_callback_method="POST",
    )
    print(f"Pointed {phone} incoming calls at {voice_url} and call status at {status_url}")


def _write_env(env_file: Path, values: dict[str, str]) -> None:
    env_file.touch(exist_ok=True)
    for key, value in values.items():
        set_key(env_file, key, value, quote_mode="never")
        print(f"  {key}={value}")
    print(f"Wrote {env_file}")


def _env_id(name: str, *, new: bool) -> str | None:
    """An ID from .env; blank (as in .env.example) counts as unset."""
    return None if new else os.getenv(name) or None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print the payload, change nothing")
    parser.add_argument("--new", action="store_true", help="create new resources even if set")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()
    load_dotenv(args.env_file)

    phone = required_env("TWILIO_PHONE_NUMBER")
    domain = public_domain()
    inactive = int(os.getenv("INACTIVE_TIMEOUT_MINUTES", "1"))
    closed = int(os.getenv("CLOSED_TIMEOUT_MINUTES", "3"))
    configuration_id = _env_id("TWILIO_CONVERSATION_CONFIGURATION_ID", new=args.new)
    operator_ids = {name: _env_id(name, new=args.new) for name, _, _ in OPERATORS}
    old_intelligence_id = _env_id("TWILIO_INTELLIGENCE_CONFIGURATION_ID", new=args.new)

    existing = _fetch_configuration(configuration_id) if configuration_id else None
    if existing:
        store_id: str | None = existing["memoryStoreId"]
    else:
        store_id = _env_id("TWILIO_MEMORY_STORE_ID", new=args.new)

    def orchestrator_payload(store: str, intelligence_id: str) -> dict[str, Any]:
        return configuration_payload(
            store_id=store,
            phone=phone,
            domain=domain,
            inactive=inactive,
            closed=closed,
            existing=existing,
            intelligence_configuration_id=intelligence_id,
            replaced_intelligence_id=old_intelligence_id,
        )

    if args.dry_run:
        for label, body in (
            *((f"{name.capitalize()} operator", payload()) for _, name, payload in OPERATORS),
            ("Intelligence Configuration", _intelligence_payload(domain, operator_ids)),
            (
                "Orchestrator Configuration",
                orchestrator_payload(
                    store_id or "<new memory store>", "<new intelligence configuration>"
                ),
            ),
        ):
            print(f"{label}:\n{json.dumps(body, indent=2)}\n")
        print("Dry run: nothing changed.")
        return

    # Each ID is written as soon as it exists, so a rerun after a failure reuses it.
    if store_id is None:
        store_id = _create_store()
        _write_env(args.env_file, {"TWILIO_MEMORY_STORE_ID": store_id})
    created = _apply_intelligence(domain, operator_ids, args.env_file)
    _write_env(args.env_file, created)
    payload = orchestrator_payload(store_id, created["TWILIO_INTELLIGENCE_CONFIGURATION_ID"])
    if configuration_id:
        _update_configuration(configuration_id, payload)
    else:
        configuration_id = _create_configuration(payload)
        _write_env(args.env_file, {"TWILIO_CONVERSATION_CONFIGURATION_ID": configuration_id})
    if old_intelligence_id:
        _delete_intelligence(old_intelligence_id)  # only once nothing links it
    point_number_at_app(phone, domain)
    print("\nNext: uv run python -m scripts.verify")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, TwilioRestException) as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
