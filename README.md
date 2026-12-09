# Luna

A Telegram companion bot. One Python process, one Postgres database, one model behind
OpenRouter. Built to run on a free Render web service with a free Neon Postgres.

Luna is a fictional adult character: confident, warm, playful, a little dominant, and she
speaks Egyptian Arabic or English depending on what you write. She remembers you between
conversations. She will not write explicit sexual content, and she does not pretend to be a
human being.

## What is in here

```
app.py               entry point: python app.py
luna/config.py       every setting, from environment variables only
luna/persona.py      Luna's character sheet, the product
luna/guard.py        the backstop for the one line she will not cross
luna/i18n.py         command replies in Egyptian Arabic and English
luna/llm.py          OpenRouter client, model fallback, retries
luna/store.py        Postgres: users, messages, memories, access, dedupe
luna/memory.py       what to remember, what to recall, how to compact
luna/telegram.py     Telegram Bot API client
luna/handlers.py     commands, access control, the conversation turn
luna/app.py          HTTP app: webhook + /health
tests/               real Postgres, fake Telegram, fake OpenRouter
```

## Run it locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN=...        # from @BotFather
export DATABASE_URL=postgresql://...  # Neon, or any Postgres
export OPENROUTER_API_KEY=...
export ALLOWED_TELEGRAM_USER_IDS=123456789
export MODE=polling                   # no public URL needed locally
python app.py
```

`MODE=polling` is for a laptop. On Render it is `MODE=webhook` with `PUBLIC_URL` set to the
service URL, and the app registers the webhook itself at startup.

## Deploy on Render + Neon

1. Neon: create a free project, copy the connection string (it already ends in
   `?sslmode=require`). Nothing else to do; the app creates its tables on first boot.
2. Render: new Web Service from this repository. Build `pip install -r requirements.txt`,
   start `python app.py`, plan Free, health check path `/health`.
3. Environment variables on Render: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`,
   `DATABASE_URL`, `OPENROUTER_API_KEY`, `PUBLIC_URL`, `MODE=webhook`, and either
   `ALLOWED_TELEGRAM_USER_IDS` or `SETUP_CODE`.
4. Keep it awake: cron-job.org, free, HTTP GET on `https://<service>.onrender.com/health`
   every 5 minutes. A free Render service sleeps after 15 minutes of no traffic; the ping is
   what stops that.

`render.yaml` in the repo does steps 2 and 3 as a blueprint if you prefer that route.

## Locking it to one person

The bot answers nobody by default. Two ways in:

- `ALLOWED_TELEGRAM_USER_IDS=123456789,987654321` in the environment, or
- `SETUP_CODE=<something random>`: send `/start <code>` once from your own Telegram account.
  That account is written into the database and the code is never needed again. Anyone else
  gets a short "this bot is private" reply and is logged.

`/id` tells you your own numeric id if you need it.

## Commands

`/start` hello, `/help` what she does, `/about` who she is and her rules, `/reset` clear the
conversation (memories stay), `/forget` erase everything she remembers about you, `/id` your
Telegram id.

## Model

`OPENROUTER_MODEL` and `OPENROUTER_FALLBACK_MODELS` are the only places a model is named.
The defaults are free OpenRouter models; if one is retired, change the variable. When the
primary model fails, the fallbacks are tried in order; when all of them fail, he gets a short
in-character apology instead of a stack trace.

Free models are rate limited by OpenRouter per account, and free models can be withdrawn
without notice. That is the trade for a zero-cost bot.

## What is deliberately left open for later

- **Images in**: the update router already ignores non-text updates politely. A photo branch
  would download the file and pass it to a vision model; the model list already includes
  vision-capable free models.
- **Voice**: same shape, plus a speech-to-text step before the turn.
- **Richer memory**: memories are rows with kind, importance and timestamps. Adding
  embeddings means adding a column and a ranker in `memory.py`; nothing else changes.
- **Personality settings**: `users.persona` is JSONB and `Persona.from_overrides` already
  reads knobs (warmth, teasing, boldness, emoji). A `/settings` command would write to it.
- **Group chats**: the handler assumes a private chat; a group branch would need a mention
  rule and per-chat history.

## Tests

```bash
pip install pytest pytest-asyncio pgserver
python -m pytest
```

The suite starts a real PostgreSQL (via `pgserver`), a fake Telegram API, and a fake
OpenRouter, then drives the actual webhook over HTTP. It covers the commands, the access
lock, memory extraction and recall, restart persistence, summarisation, model fallback,
the explicit-content guard, and duplicate updates.

What the suite cannot cover: the live Telegram API and the live OpenRouter API. Those are
verified by hand after deployment (`/health` shows `webhook_set: true` and the bot's
username).
