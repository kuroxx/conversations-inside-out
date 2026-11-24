"""Create or update the Twilio resources Conversations Inside Out needs.

First run (no TWILIO_CONVERSATION_CONFIGURATION_ID in .env):
    creates a Conversation Memory Store, the emotion Language Operator, a Conversation
    Intelligence Configuration and a Conversation Orchestrator Configuration, and writes
    their IDs to .env.

Later runs (the IDs are set): updates the operator and the Orchestrator configuration in
place. Run it again whenever the ngrok domain changes, so Twilio's callbacks point at the new
URL. The Intelligence Configuration is replaced instead: a PUT on a live one creates an
inactive version and its operators silently stop running.

Usage:
    uv run python -m scripts.setup --dry-run   # show what would be sent
    uv run python -m scripts.setup             # create or update
    uv run python -m scripts.setup --new       # create fresh resources even if IDs are set

The configuration it applies:
- GROUP_BY_PROFILE, so a person's texts and calls share one conversation (one ball)
- inactive/closed timeouts on SMS (INACTIVE/CLOSED_TIMEOUT_MINUTES, default 1/3), so the wall
  dims and seals quickly and a text within the window reopens a ball; none on VOICE, so a call
  closes on hang-up and never goes inactive mid-call
- SMS capture rules for TWILIO_PHONE_NUMBER; no VOICE capture rules, because Agent Connect
  ingests ConversationRelay voice itself (capturing it too would bill transcription twice)
- memoryExtractionEnabled, so Twilio writes observations and summaries natively
- status callbacks to TAC's /webhook and the wall's /webhooks/lifecycle
- the Intelligence Configuration: one rule that runs the emotion operator on every
  communication and posts results to /webhooks/intelligence

It also points TWILIO_PHONE_NUMBER's incoming-call webhook at the app's /twiml.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv, set_key
from twilio.base.exceptions import TwilioRestException

from app.lifecycle.emotions import OPERATOR_PROMPT, operator_output_schema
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


def operator_payload() -> dict[str, Any]:
    """The custom Language Operator that scores the nine emotions of each customer message."""
    return {
        "displayName": f"{DISPLAY_NAME}-emotions",
        "description": "Scores the nine Inside Out emotions in the customer's latest message",
        "prompt": OPERATOR_PROMPT,
        "outputFormat": "JSON",
        "outputSchema": operator_output_schema(),
    }


def intelligence_payload(*, domain: str, operator_id: str) -> dict[str, Any]:
    return {
        "displayName": f"{DISPLAY_NAME}-intelligence",
        "description": DESCRIPTION,
        "rules": [
            {
                "operators": [{"id": operator_id}],
                "triggers": [{"on": "COMMUNICATION", "parameters": {"count": 1}}],
                "actions": [
                    {
                        "type": "WEBHOOK",
                        "method": "POST",
                        "url": f"https://{domain}{INTELLIGENCE_PATH}",
                    }
                ],
            }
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
    """The full configuration body. Keeps unrelated callbacks and links from `existing`.

    Links `intelligence_configuration_id` in place of `replaced_intelligence_id`.
    """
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


def _apply_intelligence(domain: str, operator_id: str | None) -> tuple[str, str]:
    """Create or update the emotion operator, then create a fresh Intelligence Configuration."""
    api = IntelligenceApi()
    if operator_id:
        print(f"Updating emotion operator {operator_id}...")
        api.update_operator(operator_id, operator_payload())
    else:
        print("Creating emotion operator...")
        operator_id = api.create_operator(operator_payload())
        print(f"  Created {operator_id}")
    print("Creating Conversation Intelligence Configuration...")
    intelligence_id = api.create_configuration(
        intelligence_payload(domain=domain, operator_id=operator_id)
    )
    print(f"  Created {intelligence_id}")
    return operator_id, intelligence_id


def _delete_intelligence(intelligence_id: str) -> None:
    print(f"Deleting replaced Intelligence Configuration {intelligence_id}...")
    try:
        IntelligenceApi().delete_configuration(intelligence_id)
        print("  Deleted")
    except RuntimeError as exc:
        print(f"  Couldn't delete it, remove it with scripts.cleanup: {exc}")


def point_number_at_app(phone: str, domain: str) -> None:
    """Send the number's calls to TAC's /twiml and hang-ups to its call status route.

    SMS needs nothing here: the Orchestrator configuration captures it.
    """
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
    operator_id = _env_id("TWILIO_EMOTION_OPERATOR_ID", new=args.new)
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
            ("Emotion operator", operator_payload()),
            (
                "Intelligence Configuration",
                intelligence_payload(domain=domain, operator_id=operator_id or "<new operator>"),
            ),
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
    operator_id, intelligence_id = _apply_intelligence(domain, operator_id)
    _write_env(
        args.env_file,
        {
            "TWILIO_EMOTION_OPERATOR_ID": operator_id,
            "TWILIO_INTELLIGENCE_CONFIGURATION_ID": intelligence_id,
        },
    )
    payload = orchestrator_payload(store_id, intelligence_id)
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
