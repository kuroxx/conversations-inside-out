"""Pre-event check: credentials, the Orchestrator and Intelligence configurations, the tunnel.

Usage:
    uv run python -m scripts.verify
"""

import os
import sys

import httpx
from dotenv import load_dotenv
from twilio.base.exceptions import TwilioRestException

from scripts.setup import CALL_STATUS_PATH, CALLBACK_PATHS, INTELLIGENCE_PATH
from scripts.twilio_api import IntelligenceApi, public_domain, twilio_client

REQUIRED_ENV = (
    "OPENAI_API_KEY",
    "TWILIO_ACCOUNT_SID",
    "TWILIO_AUTH_TOKEN",
    "TWILIO_API_KEY",
    "TWILIO_API_SECRET",
    "TWILIO_PHONE_NUMBER",
    "TWILIO_CONVERSATION_CONFIGURATION_ID",
    "TWILIO_MEMORY_STORE_ID",
    "TWILIO_EMOTION_OPERATOR_ID",
    "TWILIO_INTELLIGENCE_CONFIGURATION_ID",
    "TWILIO_VOICE_PUBLIC_DOMAIN",
)


def main() -> int:
    load_dotenv()
    missing = [name for name in REQUIRED_ENV if not os.getenv(name)]
    if missing:
        print(f"✗ Missing environment variables: {', '.join(missing)}")
        print("  Run: uv run python -m scripts.setup")
        return 1

    failures: list[str] = []

    def check(ok: bool, label: str, hint: str = "") -> None:
        print(f"{'✓' if ok else '✗'} {label}")
        if not ok:
            failures.append(label)
            if hint:
                print(f"  {hint}")

    domain = public_domain()
    phone = os.environ["TWILIO_PHONE_NUMBER"]
    inactive = int(os.getenv("INACTIVE_TIMEOUT_MINUTES", "1"))
    closed = int(os.getenv("CLOSED_TIMEOUT_MINUTES", "3"))
    rerun = "Run: uv run python -m scripts.setup"

    try:
        config = (
            twilio_client()
            .conversations.v2.configurations(os.environ["TWILIO_CONVERSATION_CONFIGURATION_ID"])
            .fetch()
        )
    except TwilioRestException as exc:
        check(False, "Fetch the Conversation Configuration", str(exc))
        return 1

    settings = config.channel_settings or {}
    callbacks = {cb.get("url") for cb in config.status_callbacks or []}
    sms_rules = (settings.get("SMS") or {}).get("captureRules") or []

    check(
        config.memory_store_id == os.environ["TWILIO_MEMORY_STORE_ID"],
        "Configuration uses TWILIO_MEMORY_STORE_ID",
        rerun,
    )
    check(
        config.conversation_grouping_type == "GROUP_BY_PROFILE",
        "Grouping is GROUP_BY_PROFILE",
        rerun,
    )
    check(bool(config.memory_extraction_enabled), "Native memory extraction is on", rerun)
    sms_timeouts = (settings.get("SMS") or {}).get("statusTimeouts") or {}
    check(
        sms_timeouts.get("inactive") == inactive and sms_timeouts.get("closed") == closed,
        f"SMS timeouts are {inactive}/{closed} min",
        rerun,
    )
    check(
        not (settings.get("VOICE") or {}).get("statusTimeouts"),
        "VOICE has no timeouts (closes on hang-up)",
        rerun,
    )
    check(any(rule.get("to") == phone for rule in sms_rules), f"SMS to {phone} is captured", rerun)
    for path in CALLBACK_PATHS:
        check(
            f"https://{domain}{path}" in callbacks,
            f"Status callback points at https://{domain}{path}",
            "The ngrok domain changed? " + rerun,
        )

    intelligence_id = os.environ["TWILIO_INTELLIGENCE_CONFIGURATION_ID"]
    check(
        intelligence_id in (config.intelligence_configuration_ids or []),
        "Configuration links TWILIO_INTELLIGENCE_CONFIGURATION_ID",
        rerun,
    )
    try:
        rules = IntelligenceApi().fetch_configuration(intelligence_id).get("rules") or []
    except RuntimeError as exc:
        rules = []
        print(f"  {exc}")
    operator_ids = {op.get("id") for rule in rules for op in rule.get("operators") or []}
    action_urls = {a.get("url") for rule in rules for a in rule.get("actions") or []}
    for env_name, label in (
        ("TWILIO_EMOTION_OPERATOR_ID", "emotion"),
        ("TWILIO_TRAJECTORY_OPERATOR_ID", "trajectory"),
        ("TWILIO_TOPICS_OPERATOR_ID", "topics"),
    ):
        check(
            os.environ.get(env_name) in operator_ids,
            f"Intelligence Configuration runs the {label} operator",
            rerun,
        )
    check(
        f"https://{domain}{INTELLIGENCE_PATH}" in action_urls,
        f"Intelligence results go to https://{domain}{INTELLIGENCE_PATH}",
        "The ngrok domain changed? " + rerun,
    )

    numbers = twilio_client().incoming_phone_numbers.list(phone_number=phone, limit=1)
    voice_url = numbers[0].voice_url if numbers else None
    check(
        voice_url == f"https://{domain}/twiml",
        f"Calls to {phone} go to https://{domain}/twiml",
        f"Currently {voice_url or 'not on this account'}. {rerun}",
    )
    status_url = numbers[0].status_callback if numbers else None
    check(
        status_url == f"https://{domain}{CALL_STATUS_PATH}",
        f"Call status for {phone} goes to https://{domain}{CALL_STATUS_PATH}",
        f"Currently {status_url or 'not set'}. {rerun}",
    )

    try:
        health = httpx.get(f"https://{domain}/health", timeout=5)
        check(health.status_code == 200, f"App is reachable at https://{domain}")
    except httpx.HTTPError as exc:
        check(
            False,
            f"App is reachable at https://{domain}",
            f"Start ngrok and `uv run python -m app.main` ({exc.__class__.__name__})",
        )

    print("\nReady for the demo." if not failures else f"\n{len(failures)} check(s) failed.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
