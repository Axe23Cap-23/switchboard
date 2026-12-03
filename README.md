# Switchboard

Routes messages between ChatGPT, a Claude bot, and a Grok bot hierarchy.

```
ChatGPT --> switchboard --> claude_bot
                        \-> grok_bot_a --> grok_bot_b
                                       \-> grok_bot_c
                                       \-> grok_bot_d
```

`claude_bot` and `grok_bot_a` are equal peers under the switchboard.
`grok_bot_a` can delegate a task to its own worker bots, waits for their
replies, summarizes, and reports back through the switchboard to whoever
asked. Every task — top-level and delegated — shows up live on the
dashboard.

## Setup

```bash
cd switchboard
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...
export XAI_API_KEY=xai-...
uvicorn app:app --reload --port 8000
```

Open the dashboard: http://localhost:8000/dashboard

## Sending a task

```bash
curl -X POST http://localhost:8000/message \
  -H "Content-Type: application/json" \
  -d '{"to": "grok_bot_a", "content": "Research three competitors and summarize their pricing"}'
```

or

```bash
curl -X POST http://localhost:8000/message \
  -H "Content-Type: application/json" \
  -d '{"to": "claude_bot", "content": "Draft a follow-up email to the vendor"}'
```

Both return `{"task_id": ..., "status": "done", "result": "..."}` once
finished — this is the same response ChatGPT's Action will get back.

## Wiring up ChatGPT

Custom GPT Actions are no longer available on personal ChatGPT accounts.
Instead, this connects via MCP:

1. In ChatGPT, go to **Settings → Apps & Connectors** (or **Plugins**,
   depending on your account) and turn on **Developer Mode** if prompted.
2. Click **Add custom connector**.
3. Name it "Switchboard" and paste this URL:
   `https://your-server.onrender.com/mcp`
4. Connect — no authentication needed for this basic setup.
5. In a chat, enable the connector from the tools/plus menu, then ask
   ChatGPT to use it, e.g. "use the switchboard connector to ask grok_bot_a
   to summarize today's tech news."

ChatGPT will call the `send_message` tool with `to` and `content`, get the
result back, and can relay it to you in the conversation.

## What's stubbed out, on purpose

This is a starting scaffold, not a production service:

- **In-memory task store** (`TASKS` dict in `app.py`) — restarting the
  server loses history. Swap in SQLite or Postgres once this matters.
- **No auth** on `/message` or `/dashboard` — add an API key check before
  exposing this on the public internet.
- **Synchronous dispatch** — `/message` waits for the whole chain
  (including delegated sub-tasks) before responding. Fine for a few
  worker bots; move to background jobs + polling if tasks get slow or
  numerous.
- **No retry logic** — if a worker bot's API call fails, that sub-task is
  marked `"error"` and the rest still complete.
- **Adding more worker bots**: just add entries to `BOTS` in `app.py` and
  list their IDs under `grok_bot_a`'s `"children"`.

## Merlin — voice Q&A over your numbers

Open **`/merlin`** on your phone or computer (for example
`https://your-server.onrender.com/merlin`), tap the orb once, then say
**"Hey Merlin, what were sales yesterday?"**. Merlin reads every report it
has, asks Claude, and says the answer out loud. You can also say just
"Hey Merlin", wait for the chime, then ask. Tapping the orb skips the wake
word. Follow-up questions ("and the week before?") work.

**Getting your numbers in:** export reports (for example from Raptor One)
as PDF, CSV or Excel and either upload them under *Reports & settings* on the
Merlin page or put them in the `merlin_data/` folder. For numbers that
should stay live, publish a Google Sheet as CSV (*File → Share → Publish
to web → CSV*) and list the link(s) in `MERLIN_SHEET_URLS`.

| Env var | What it does |
|---|---|
| `ANTHROPIC_API_KEY` | Required. Merlin uses Claude Opus 5.5. |
| `MERLIN_PASSCODE` | **Set this before you deploy.** Without it anyone with the URL can read your numbers. Enter the same passcode once on the Merlin page. |
| `MERLIN_SHEET_URLS` | Optional, comma-separated published-CSV Google Sheet links. |
| `MERLIN_DATA_DIR` | Folder for uploaded reports (default `merlin_data`). On Render, attach a persistent disk and point this at it, or uploads vanish on every redeploy. |
| `MERLIN_MODEL` | Override the Claude model. |

**On iPhone — two ways to use Merlin:**

1. **Merlin button — double-tap the back of your phone (no Siri).**
   Works with the screen off or locked. In the Shortcuts app tap **+**,
   name the shortcut **Merlin**, and add:
   - **Dictate Text** (Stop Listening: After Pause)
   - **Get Contents of URL** — `https://your-server.onrender.com/merlin/voice`,
     Method **POST**, add header `X-Merlin-Passcode` = your passcode,
     Request Body **Form** with field `question` = *Dictated Text*
   - **Speak Text** — *Contents of URL*

   Then **Settings → Accessibility → Touch → Back Tap → Double Tap →
   Merlin**. (On iPhones with an Action Button you can use **Settings →
   Action Button → Shortcut → Merlin** instead.) Double-tap, ask, and
   Merlin answers out loud. Follow-up questions remember the previous few.
2. **The Merlin page in Safari** (screen on). Open `/merlin` in Safari
   (not a home-screen icon) and tap the orb once. Merlin then listens for
   "Hey Merlin". To stop the mic prompt from appearing over and over, tap
   **aA → Website Settings → Microphone → Allow**. If iPhone stops
   listening after an answer, the orb says "Tap to talk"; one tap gets it
   going again.

The page must be on HTTPS for the mic to work (Render gives you this).
On Android or a computer, Chrome works best for the wake word.

Merlin is also a switchboard bot: send `{"to": "merlin", ...}` to
`/message`, or ask ChatGPT to use the connector with `to = "merlin"`.
