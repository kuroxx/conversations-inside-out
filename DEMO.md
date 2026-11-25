# Demo

Notes for preparing and running the demo. For setup, see the [RUNBOOK](RUNBOOK.md).

## Before the talk

1. Set `FRIEND_PHONE_NUMBER` in `.env` (E.164, verified on a trial account) and restart the app.
2. `uv run python -m scripts.verify` passes, and the wall shows "Text or call" with the demo number.
3. Rehearse the [On stage](#on-stage) steps with real phones and the wall on the big screen. The
   Twilio Console debugger should show no webhook errors.
4. Clear the presenter's and rehearsal phones' memories. For each number:

   ```bash
   uv run python -m scripts.recall_memory +123456789 | grep 'mem_pro*'  # prints "Profile <id>"
   uv run python -m scripts.cleanup profile <id> --yes
   ```

5. Optional, in case memory extraction lags after the close:

   ```bash
   uv run python -m scripts.seed_profile +123456789 -o "Demo went smoothly last time."
   ```

6. Clear the wall: stop the app, run `rm -f data/wall.sqlite3` and restart it.

## On stage

1. The audience and the presenter text Riley at the same time. Each person gets a ball, and
   Riley asks what to call them. The presenter says they're going to a meetup tonight and
   looking forward to it.
2. Click **Close all conversations** on the wall. The balls seal.
3. The presenter calls and talks about how nervous and anxious they are about the talk. Riley
   offers to call a friend.
