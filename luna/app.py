"""HTTP app: Telegram webhook, health check, and the wiring in between."""
from __future__ import annotations

import asyncio
import logging
import os
import time

from aiohttp import web

from .config import VERSION, Config, load_config
from .handlers import Bot
from .llm import LLM
from .store import Store
from .telegram import Telegram

log = logging.getLogger("luna")

STARTED_AT = time.time()
WEBHOOK_PATH = "/telegram/webhook"


def _log_setup(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


def build_app(cfg: Config) -> web.Application:
    app = web.Application()
    state: dict = {"cfg": cfg, "store": None, "llm": None, "tg": None, "bot": None, "webhook": None,
                   "poll_task": None, "me": None}

    async def health(_request: web.Request) -> web.Response:
        info = {
            "ok": True,
            "service": "luna",
            "version": VERSION,
            "mode": cfg.mode,
            "uptime_s": round(time.time() - STARTED_AT, 1),
            "model": cfg.openrouter_model,
            "fallbacks": cfg.fallback_models,
            "config_missing": cfg.missing(),
            "webhook_set": bool(state.get("webhook")),
            "bot": (state.get("me") or {}).get("username"),
            "allowlist_env": len(cfg.allowed_ids),
        }
        store: Store | None = state["store"]
        if store is not None:
            try:
                info["db"] = await asyncio.wait_for(store.health(), timeout=10)
            except Exception as exc:
                info["db"] = {"error": repr(exc)[:200]}
                info["ok"] = False
        else:
            info["db"] = {"error": "not connected"}
            info["ok"] = False
        return web.json_response(info, status=200 if info["ok"] else 503)

    async def index(_request: web.Request) -> web.Response:
        return web.Response(text="Luna is awake.\n", content_type="text/plain")

    async def webhook(request: web.Request) -> web.Response:
        if cfg.webhook_secret:
            header = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if header != cfg.webhook_secret:
                log.warning("webhook rejected: bad secret")
                raise web.HTTPForbidden(text="forbidden")
        try:
            update = await request.json()
        except Exception:
            return web.json_response({"ok": True})
        bot: Bot | None = state["bot"]
        store: Store | None = state["store"]
        if bot is None or store is None or not cfg.usable:
            return web.json_response({"ok": True})
        update_id = update.get("update_id")
        if isinstance(update_id, int):
            try:
                if not await store.mark_update(update_id):
                    log.info("duplicate update %s ignored", update_id)
                    return web.json_response({"ok": True})
            except Exception:
                log.exception("dedupe failed, processing anyway")
        try:
            await asyncio.wait_for(bot.handle_update(update), timeout=55)
        except asyncio.TimeoutError:
            log.error("update %s timed out", update_id)
            await store.log_event("error", "timeout", f"update={update_id}")
        except Exception as exc:
            log.exception("update failed")
            await store.log_event("error", "webhook", repr(exc)[:500])
        return web.json_response({"ok": True})

    app["luna"] = state
    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.router.add_get("/healthz", health)
    app.router.add_post(WEBHOOK_PATH, webhook)

    async def on_startup(app: web.Application) -> None:
        _log_setup(cfg.log_level)
        log.info("Luna %s starting: mode=%s missing=%s", VERSION, cfg.mode, cfg.missing() or "none")
        if not cfg.usable:
            log.error("Not configured yet. Missing: %s. Health check will report it.", ", ".join(cfg.missing()))
            return
        store = Store(cfg.database_url)
        await store.connect()
        state["store"] = store
        llm = LLM(
            cfg.openrouter_key,
            cfg.openrouter_base,
            cfg.openrouter_model,
            cfg.fallback_models,
            timeout=cfg.llm_timeout,
            retries=cfg.llm_retries,
        )
        state["llm"] = llm
        tg = Telegram(cfg.telegram_token, cfg.telegram_api_base)
        state["tg"] = tg
        state["bot"] = Bot(cfg, store, llm, tg)
        me = await tg.get_me()
        state["me"] = me.get("result") or {}
        if state["me"]:
            log.info("Telegram bot @%s ready", state["me"].get("username"))
        else:
            log.error("Telegram getMe failed: %s", str(me)[:200])

        if cfg.mode == "polling":
            state["poll_task"] = asyncio.create_task(_poll_loop(cfg, state))
        elif cfg.public_url:
            result = await tg.set_webhook(f"{cfg.public_url}{WEBHOOK_PATH}", cfg.webhook_secret)
            state["webhook"] = bool(result.get("ok"))
            log.info("setWebhook -> %s %s", result.get("ok"), result.get("description", ""))
            if not result.get("ok"):
                await store.log_event("error", "set_webhook", str(result)[:400])
        else:
            log.warning("PUBLIC_URL not set, so no webhook was registered (polling fallback is off)")

    async def on_cleanup(app: web.Application) -> None:
        bot: Bot | None = state.get("bot")
        if bot is not None:
            try:
                await bot.drain()
            except Exception:
                log.exception("draining background work failed")
        task = state.get("poll_task")
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        tg: Telegram | None = state.get("tg")
        if tg:
            await tg.close()
        store: Store | None = state.get("store")
        if store:
            await store.close()
        log.info("Luna stopped")

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


async def _poll_loop(cfg: Config, state: dict) -> None:
    """Long polling, for local runs and for hosts without a public URL."""
    tg: Telegram = state["tg"]
    bot: Bot = state["bot"]
    store: Store = state["store"]
    offset: int | None = None
    await tg.delete_webhook()
    log.info("polling for updates")
    while True:
        try:
            updates = await tg.get_updates(offset, timeout=25)
            for update in updates:
                offset = (update.get("update_id") or 0) + 1
                uid = update.get("update_id")
                if isinstance(uid, int) and not await store.mark_update(uid):
                    continue
                try:
                    await bot.handle_update(update)
                except Exception as exc:
                    log.exception("poll update failed")
                    await store.log_event("error", "poll", repr(exc)[:500])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("poll error: %s", exc)
            await asyncio.sleep(3)


def main() -> None:
    cfg = load_config()
    _log_setup(cfg.log_level)
    app = build_app(cfg)
    port = cfg.port or int(os.environ.get("PORT", "8080"))
    web.run_app(app, host="0.0.0.0", port=port, print=None, access_log=None)


if __name__ == "__main__":
    main()
