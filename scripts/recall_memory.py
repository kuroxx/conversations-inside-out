"""Print what Conversation Memory holds for a phone number.

Usage:
    uv run python -m scripts.recall_memory +14155550142
    uv run python -m scripts.recall_memory +14155550142 --conversation-id <id>
    uv run python -m scripts.recall_memory +14155550142 "first day at work"
"""

import argparse
import json

from dotenv import load_dotenv

from scripts.twilio_api import MemoryApi


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("phone", help="E.164 phone number, e.g. +14155550142")
    parser.add_argument("query", nargs="?", help="optional semantic search query")
    parser.add_argument("--conversation-id", help="recall for one conversation")
    parser.add_argument("--observations-limit", type=int, default=10)
    parser.add_argument("--summaries-limit", type=int, default=5)
    args = parser.parse_args()

    api = MemoryApi.from_env()
    profile_id = api.lookup_profile(args.phone)
    if profile_id is None:
        raise SystemExit(f"No Memory profile for {args.phone} yet")

    result = api.recall(
        profile_id,
        args.query,
        conversation_id=args.conversation_id,
        observations_limit=args.observations_limit,
        summaries_limit=args.summaries_limit,
    )
    print(f"Profile {profile_id}")
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
