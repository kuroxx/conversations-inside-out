"""Delete the demo's Twilio resources by ID.

Usage:
    uv run python -m scripts.cleanup orchestrator <configuration-id>
    uv run python -m scripts.cleanup intelligence <intelligence-configuration-id>
    uv run python -m scripts.cleanup operator <operator-id>
    uv run python -m scripts.cleanup memory <store-id>
    uv run python -m scripts.cleanup profile <profile-id>

Warnings:
    Deleting a Memory Store also deletes its profiles, observations, and summaries.
    Profile deletion needs TWILIO_MEMORY_STORE_ID, because profiles belong to a store.
    Delete the Orchestrator configuration before its Memory Store and Intelligence
    Configuration, and the Intelligence Configuration before its operator.
"""

import argparse
from collections.abc import Callable
from typing import Literal

from dotenv import load_dotenv

from scripts.twilio_api import IntelligenceApi, required_env, twilio_client

ResourceKind = Literal["orchestrator", "intelligence", "operator", "memory", "profile"]
RESOURCE_KINDS: tuple[ResourceKind, ...] = (
    "orchestrator",
    "intelligence",
    "operator",
    "memory",
    "profile",
)

CASCADE_WARNINGS = {
    "memory": "This also deletes every profile, observation, and summary in the store.",
}


def _delete_intelligence(kind: ResourceKind, resource_id: str) -> bool:
    api = IntelligenceApi()
    if kind == "intelligence":
        api.delete_configuration(resource_id)
    else:
        api.delete_operator(resource_id)
    return True  # IntelligenceApi raises on any error


def _delete(kind: ResourceKind, resource_id: str) -> bool:
    if kind in ("intelligence", "operator"):
        return _delete_intelligence(kind, resource_id)
    client = twilio_client()
    handlers: dict[ResourceKind, Callable[[], bool]] = {
        "orchestrator": lambda: client.conversations.v2.configurations(resource_id).delete(),
        "memory": lambda: client.memory.v1.stores(resource_id).delete(),
        "profile": lambda: client.memory.v1.profiles(
            required_env("TWILIO_MEMORY_STORE_ID"), resource_id
        ).delete(),
    }
    return handlers[kind]()


def _confirm(kind: ResourceKind, resource_id: str) -> bool:
    print(f"Delete {kind} resource {resource_id}?")
    if warning := CASCADE_WARNINGS.get(kind):
        print(f"WARNING: {warning}")
    return input("Type yes to confirm: ").strip().lower() == "yes"


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kind", choices=RESOURCE_KINDS)
    parser.add_argument("resource_id")
    parser.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    args = parser.parse_args()

    if not args.yes and not _confirm(args.kind, args.resource_id):
        print("Deletion cancelled.")
        return
    print(f"Deleting {args.kind} {args.resource_id}...")
    if not _delete(args.kind, args.resource_id):
        raise RuntimeError(f"Twilio did not confirm deletion of {args.kind} {args.resource_id}")
    print("Deleted.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(f"Cleanup failed: {exc}") from exc
