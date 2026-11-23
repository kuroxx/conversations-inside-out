"""Move a conversation to INACTIVE or CLOSED now, instead of waiting for the timeouts.

Handy for rehearsals: the wall dims or seals the ball straight away, and Twilio starts
extracting observations and summaries. Ball IDs are conversation IDs:
`curl localhost:8000/api/balls`.

Usage:
    uv run python -m scripts.close_conversation <conversation-id>
    uv run python -m scripts.close_conversation <conversation-id> --status INACTIVE
"""

import argparse

from dotenv import load_dotenv
from twilio.rest.conversations.v2.conversation import ConversationList

from scripts.twilio_api import twilio_client


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("conversation_id")
    parser.add_argument("--status", choices=("INACTIVE", "CLOSED"), default="CLOSED")
    args = parser.parse_args()

    conversation = (
        twilio_client()
        .conversations.v2.conversations(args.conversation_id)
        .patch(
            patch_conversation_by_id_request=ConversationList.PatchConversationByIdRequest(
                {"status": args.status}
            )
        )
    )
    print(f"{conversation.id or args.conversation_id} → {args.status}")


if __name__ == "__main__":
    main()
