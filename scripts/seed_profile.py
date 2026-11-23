"""Give a phone number some memories before the demo, so the agent welcomes it back.

Shows the "context" half of the story on the first text: the persona refers to what it
already knows instead of starting cold.

Usage:
    uv run python -m scripts.seed_profile +14155550142
    uv run python -m scripts.seed_profile +14155550142 -o "Loves rainy days" -o "Has a dog"
"""

import argparse
from datetime import UTC, datetime

from dotenv import load_dotenv

from scripts.twilio_api import MemoryApi

DEFAULT_OBSERVATIONS = (
    "Visited Conversations Inside Out before and shared a happy memory about a family trip.",
)


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("phone", help="E.164 phone number, e.g. +14155550142")
    parser.add_argument("-o", "--observation", action="append", help="memory to save (repeatable)")
    args = parser.parse_args()

    api = MemoryApi.from_env()
    profile_id = api.lookup_profile(args.phone) or api.create_profile(args.phone)
    now = datetime.now(UTC).isoformat()
    observations = args.observation or list(DEFAULT_OBSERVATIONS)
    api.add_observations(
        profile_id,
        [{"content": text, "source": "demo_seed", "occurredAt": now} for text in observations],
    )
    print(f"Seeded {len(observations)} memories for profile {profile_id}")


if __name__ == "__main__":
    main()
