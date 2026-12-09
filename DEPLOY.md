# Deploying Luna

Everything below is done by the person deploying. No secrets belong in this file.

## 1. Accounts (all free, no card)

| Account | What it is for | What to keep |
| --- | --- | --- |
| @BotFather in Telegram | the bot itself | the token, straight into the vault |
| OpenRouter | the model | an API key |
| Neon | Postgres for memory | the connection string |
| Render | running the app | the service URL |
| cron-job.org | keeping the free service awake | the health URL |

## 2. Values that go into Render's environment

| Variable | Where it comes from |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | BotFather, `/newbot` |
| `TELEGRAM_WEBHOOK_SECRET` | any random string; the app refuses webhook calls without it |
| `DATABASE_URL` | Neon connection string, keep `?sslmode=require` |
| `OPENROUTER_API_KEY` | OpenRouter keys page |
| `PUBLIC_URL` | the Render URL, e.g. `https://luna-bot.onrender.com` |
| `MODE` | `webhook` |
| `ALLOWED_TELEGRAM_USER_IDS` | the numeric Telegram id of the only person allowed in |
| `OPENROUTER_MODEL` | optional; defaults to a free model |

## 3. Order

1. Neon project, copy the connection string.
2. Render web service from the public repo, plan Free, health check `/health`.
3. Paste the environment variables, deploy, wait for the build.
4. Open `https://<service>/health`. It should say `"ok": true`, `"webhook_set": true`, and
   show the bot's username. That single page proves the database, the token and the webhook.
5. cron-job.org: HTTP GET on `https://<service>/health` every 5 minutes. Without it a free
   Render service sleeps after 15 minutes and the first message of the day is slow.
6. Send the bot `/start`, then `/help`. Then send a normal sentence and check the reply.
7. Send `/reset` and confirm the conversation clears while her memories stay. Send `/forget`
   to confirm the memories go.

## 4. If the model misbehaves

`/health` shows the model in use. If the free model is withdrawn, change
`OPENROUTER_MODEL` to another free id from OpenRouter's model list and redeploy. The fallbacks
in `OPENROUTER_FALLBACK_MODELS` are tried automatically before Luna apologises.
