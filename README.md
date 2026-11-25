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

Each person who texts or calls the demo number becomes a memory ball, inspired by Pixar's *Inside
Out*. The ball's colour blends their emotions as they talk, and its state follows the conversation
as Twilio manages it: it glows while they're active, dims when they go quiet, and seals onto a
shelf as a memory when the conversation closes. If they come back later, the agent remembers them.

- **Agent:** [Twilio Agent Connect](https://www.twilio.com/docs/conversations/agent-connect)
  connects texts and calls to an agent built with the OpenAI Agents SDK, with the person's memories
  added to its prompt.
- **Mood:** [Conversation Intelligence](https://www.twilio.com/docs/conversations/intelligence)
  scores each message for emotions, which set the ball's colours, tracks whether the mood is
  improving every few exchanges, and lists the conversation's topics when it closes.
- **Timing:** [Conversation Orchestrator](https://www.twilio.com/docs/conversations/orchestrator)
  moves each conversation from active to inactive to closed.
- **Context:** [Conversation Memory](https://www.twilio.com/docs/conversations/memory) stores
  each person's summaries and memories so they're recognised when they return.

```mermaid
flowchart LR
  user(["👤 User"]) --> text["💬 Text"] & voice["📞 Voice"]
  text & voice --> tac

  subgraph twilio[" "]
    tac["<small>Twilio</small><br/><b>Agent Connect</b><br/><small>channels</small>"]
    orch["<small>Conversation</small><br/><b>Orchestrator</b><br/><small>active → closed</small>"]
    ci["<small>Conversation</small><br/><b>Intelligence</b><br/><small>emotion scores</small>"]
    mem["<small>Conversation</small><br/><b>Memory</b><br/><small>summaries · observations</small>"]
  end

  app["<b>Your app</b><br/><small>OpenAI agent · wall</small>"]
  screen(["🖥️ Wall on the big screen"])

  tac <-- "messages · replies" --> app
  tac -- "captures the conversation" --> orch
  orch -- "each message" --> ci
  orch -- "status" --> app
  ci -- "emotions" --> app
  orch -- "on close: write summaries<br/>+ observations" --> mem
  mem -- "recall" --> app
  app --> screen

  classDef tw fill:#1A1726,stroke:#E8899B,stroke-width:2px,color:#fff
  classDef you fill:#1A1726,stroke:#5E5873,stroke-width:2px,color:#fff
  class tac,orch,ci,mem tw
  class user,text,voice,app,screen you
  style twilio fill:none,stroke:none
```

<sub>Coral borders are Twilio; grey is yours.</sub>


## Disclaimer

An independent demo inspired by Pixar's *Inside Out*. It isn't affiliated with or endorsed by
Disney or Pixar.


## License

[MIT](LICENSE) © 2026 Anni Chen
