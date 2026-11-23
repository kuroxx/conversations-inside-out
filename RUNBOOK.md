# Runbook

How to set up and run this repo. For what it is, see the [README](README.md), which also lists the
[prerequisites](README.md#prerequisites).

## Setup

```bash
uv sync
cp .env.example .env               # fill in Twilio and OpenAI credentials
ngrok http 8000                    # set TWILIO_VOICE_PUBLIC_DOMAIN to this domain, no https://
uv run python -m scripts.setup     # add --dry-run to preview
uv run python -m scripts.verify
```

`scripts.setup` creates the Twilio resources (Memory Store, emotion Language Operator,
Intelligence Configuration and Orchestrator Configuration), points the phone number's webhooks at
the app, and writes the resource IDs to `.env`. Leave the four `TWILIO_*_ID` values blank on the
first run. If the ngrok domain changes, rerun it; with the IDs set, it updates the existing
resources.

## Running

```bash
ngrok http 8000
uv run python -m app.main          # then open http://localhost:8000
```

| Variable | Default | Purpose |
|---|---|---|
| `PERSONA` | `memory_keeper` | Agent prompt, a file in `personas/` |
| `INACTIVE_TIMEOUT_MINUTES` | `1` | Idle time before a conversation goes inactive |
| `CLOSED_TIMEOUT_MINUTES` | `3` | Idle time before it closes |
| `OPENAI_MODEL` | `gpt-5.4-mini` | Model for the agent's replies |

Timeout changes take effect after rerunning `scripts.setup`.

## Scripts

Run with `uv run python -m scripts.<name>`.

| Script | Purpose |
|---|---|
| `setup [--dry-run] [--new]` | Create or update Twilio resources and write their IDs to `.env` |
| `verify` | Check the configuration, callbacks, number webhook and tunnel |
| `close_conversation <id> [--status INACTIVE]` | Force a status change (IDs from `/api/balls`) |
| `seed_profile <phone> -o "memory"` | Add observations to a profile |
| `recall_memory <phone> [query]` | Print what Conversation Memory holds for a number |
| `cleanup orchestrator\|intelligence\|operator\|memory\|profile <id>` | Delete a resource (asks for confirmation) |

## Development

```bash
uv run pytest
uv run ruff check app scripts tests && uv run ruff format --check app scripts tests
```

Tests need no credentials.

## Troubleshooting

Start with `scripts.verify`, the ngrok inspector at `http://localhost:4040`, and
`TWILIO_LOG_LEVEL=DEBUG`. Most webhook problems after an ngrok restart are fixed by rerunning
`scripts.setup`.

- **App won't start:** it lists missing settings. A configuration fetch error means a bad API
  key or `TWILIO_CONVERSATION_CONFIGURATION_ID`.
- **Texts don't create a ball:** the SMS capture rules must include the number, and `/webhook`
  must be a status callback.
- **Balls never dim or seal:** `/webhooks/lifecycle` must be a callback on the current ngrok
  domain. 403s in the Twilio debugger mean `TWILIO_AUTH_TOKEN` is wrong.
- **Balls never change colour:** `/webhooks/intelligence` must be the Intelligence
  Configuration's webhook on the current ngrok domain.
- **No memories on a closed ball:** extraction lags the close. Open the ball again or run
  `scripts.recall_memory`.

## Teardown

Delete in this order. Deleting the Memory Store deletes all its profiles, observations and
summaries.

```bash
uv run python -m scripts.cleanup orchestrator <TWILIO_CONVERSATION_CONFIGURATION_ID>
uv run python -m scripts.cleanup intelligence <TWILIO_INTELLIGENCE_CONFIGURATION_ID>
uv run python -m scripts.cleanup operator <TWILIO_EMOTION_OPERATOR_ID>
uv run python -m scripts.cleanup memory <TWILIO_MEMORY_STORE_ID>
rm -f data/wall.sqlite3
```
