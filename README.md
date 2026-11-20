# conversations-inside-out

A live-event demo that turns each text or call into a memory ball on a big screen, showing how
Twilio manages a conversation's lifecycle and memory.

> **Talk: Conversations Inside Out**
>
> Good conversations come down to timing and context: reading the mood in the moment and remembering what matters after. In this live demo, we'll turn conversations inside out with Twilio Conversations, following them from the first hello to the moments worth keeping as core memories. Bring your phone and help us read the room.

**To set it up and run it, follow the [RUNBOOK](RUNBOOK.md).**


## Prerequisites

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- [ngrok](https://ngrok.com/) (or another HTTPS tunnel)
- A Twilio account with an SMS- and voice-capable phone number
- An OpenAI API key


## How it works

The app is Python and FastAPI, and the wall is a browser page that updates live. 

Each person who texts or calls the demo number becomes an Inside Out–style memory ball. The ball's
colour blends their emotions as they talk, and its state follows the conversation as Twilio manages
it: it glows while they're active, dims when they go quiet, and seals onto a shelf as a memory when
the conversation closes. If they come back later, the agent remembers them.

- **Agent:** [Twilio Agent Connect](https://www.twilio.com/docs/conversations/agent-connect)
  connects texts and calls to an OpenAI agent that replies to each person.
- **Mood:** [Conversation Intelligence](https://www.twilio.com/docs/conversations/intelligence)
  scores each message for emotions, which set the ball's colours.
- **Timing:** [Conversation Orchestrator](https://www.twilio.com/docs/conversations/orchestrator)
  moves each conversation from active to inactive to closed.
- **Context:** [Conversation Memory](https://www.twilio.com/docs/conversations/memory) stores
  each person's summaries and memories so they're recognised when they return.

```mermaid
flowchart LR
  person([Text or call]) --> tac

  subgraph twilio[Twilio]
    tac[Agent Connect]
    ci[Conversation Intelligence]
    orch[Conversation Orchestrator]
    mem[Conversation Memory]
  end

  subgraph app[app/]
    twilio_app[twilio_app.py]
    agent[agent.py<br/>OpenAI]
    lifecycle[lifecycle.py]
    store[(store.py<br/>SQLite)]
    events[events.py]
    wall[wall.py]
  end

  tac <--> twilio_app
  twilio_app <--> agent
  ci -- emotions --> twilio_app
  orch -- status --> twilio_app
  mem -- summaries, memories --> twilio_app
  twilio_app --> lifecycle
  lifecycle --> store
  lifecycle --> events
  events --> wall
  store --> wall
  wall -- WebSocket --> screen([Wall on the big screen<br/>static/])
```


## License

[MIT](LICENSE) © 2026 Anni Chen
