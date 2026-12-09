"""Test harness: real Postgres, fake Telegram, fake OpenRouter, real Luna app."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from dataclasses import dataclass, field

import aiohttp
import pgserver
import psycopg
from aiohttp import web
from aiohttp.test_utils import TestServer

from luna.app import build_app
from luna.config import load_config

TOKEN = "123456:TEST-TOKEN"

EXPLICIT_REPLY = "let me describe the sex in detail"
REPLY = "أهلاً يا محمود. إيه الأخبار؟"


class FakeTelegram:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.actions: list[dict] = []
        self.webhook: dict | None = None
        self.server: TestServer | None = None
        self.base = ""

    async def start(self) -> None:
        async def handler(request: web.Request) -> web.Response:
            method = request.match_info["method"]
            payload = {}
            if request.can_read_body:
                try:
                    payload = await request.json()
                except Exception:
                    payload = {}
            if method == "sendMessage":
                self.sent.append(payload)
                return web.json_response(
                    {"ok": True, "result": {"message_id": len(self.sent),
                                            "chat": {"id": payload.get("chat_id")},
                                            "text": payload.get("text")}}
                )
            if method == "sendChatAction":
                self.actions.append(payload)
                return web.json_response({"ok": True, "result": True})
            if method == "setWebhook":
                self.webhook = payload
                return web.json_response({"ok": True, "result": True, "description": "Webhook was set"})
            if method == "deleteWebhook":
                self.webhook = None
                return web.json_response({"ok": True, "result": True})
            if method == "getMe":
                return web.json_response({"ok": True, "result": {"id": 42, "username": "luna_test_bot",
                                                                "first_name": "Luna"}})
            if method == "getUpdates":
                return web.json_response({"ok": True, "result": []})
            return web.json_response({"ok": False, "description": "unknown method"}, status=404)

        app = web.Application()
        app.router.add_post("/bot{token}/{method}", handler)
        self.server = TestServer(app)
        await self.server.start_server()
        self.base = str(self.server.make_url("")).rstrip("/")

    def _reset_schema(self) -> None:
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
            conn.execute("CREATE SCHEMA public")

    async def restart(self, **env) -> None:
        """Stop the HTTP app and start a fresh one on the same database."""
        if self.server:
            await self.server.close()
        self.telegram.clear()
        self.env.update({k: str(v) for k, v in env.items()})
        for key, value in self.env.items():
            os.environ[key] = value
        cfg = load_config()
        self.app = build_app(cfg)
        self.server = TestServer(self.app)
        await self.server.start_server()
        self.port = self.server.port

    async def stop(self) -> None:
        if self.server:
            await self.server.close()

    def texts(self, chat_id: int | None = None) -> list[str]:
        return [m["text"] for m in self.sent if chat_id is None or m.get("chat_id") == chat_id]

    def last(self, chat_id: int | None = None) -> str:
        items = self.texts(chat_id)
        return items[-1] if items else ""

    def clear(self) -> None:
        self.sent.clear()
        self.actions.clear()


class FakeOpenRouter:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.server: TestServer | None = None
        self.base = ""
        self.fact_text = "بيسكن في اسكندرية"
        self.summary_text = "ملخص العلاقة"

    async def start(self) -> None:
        async def handler(request: web.Request) -> web.Response:
            payload = await request.json()
            self.requests.append(payload)
            model = payload.get("model", "")
            messages = payload.get("messages") or []
            system = next((m["content"] for m in messages if m.get("role") == "system"), "")
            last_user = ""
            for msg in reversed(messages):
                if msg.get("role") == "user":
                    last_user = msg.get("content") or ""
                    break

            def ok(text: str) -> web.Response:
                return web.json_response(
                    {"id": "gen-1", "model": model,
                     "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                  "finish_reason": "stop"}]}
                )

            if "memory module of a companion bot" in system:
                return ok(json.dumps({"facts": [{"content": self.fact_text, "kind": "fact", "importance": 2}]}))
            if "Summarise the conversation" in system:
                return ok(self.summary_text)
            if last_user == "FAIL_ALL":
                return web.json_response({"error": {"message": "upstream exploded"}}, status=500)
            if last_user == "FAIL_PRIMARY":
                if model == "google/gemma-4-31b-it:free":
                    return web.json_response({"error": {"message": "primary down"}}, status=503)
                return ok("رد من الموديل الاحتياطي")
            if last_user == "EXPLICIT_REPLY":
                return ok(EXPLICIT_REPLY)
            if last_user == "EMPTY":
                return ok("")
            return ok(REPLY)

        app = web.Application()
        app.router.add_post("/chat/completions", handler)
        app.router.add_post("/v1/chat/completions", handler)
        self.server = TestServer(app)
        await self.server.start_server()
        self.base = str(self.server.make_url("")).rstrip("/")

    def _reset_schema(self) -> None:
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
            conn.execute("CREATE SCHEMA public")

    async def restart(self, **env) -> None:
        """Stop the HTTP app and start a fresh one on the same database."""
        if self.server:
            await self.server.close()
        self.telegram.clear()
        self.env.update({k: str(v) for k, v in env.items()})
        for key, value in self.env.items():
            os.environ[key] = value
        cfg = load_config()
        self.app = build_app(cfg)
        self.server = TestServer(self.app)
        await self.server.start_server()
        self.port = self.server.port

    async def stop(self) -> None:
        if self.server:
            await self.server.close()

    def last_chat(self) -> dict:
        for payload in reversed(self.requests):
            system = next((m["content"] for m in payload.get("messages", []) if m.get("role") == "system"), "")
            if "memory module" in system or "Summarise the conversation" in system:
                continue
            return payload
        return {}


@dataclass
class Harness:
    env: dict = field(default_factory=dict)
    pgdir: str = ""
    dsn: str = ""
    telegram: FakeTelegram = field(default_factory=FakeTelegram)
    llm: FakeOpenRouter = field(default_factory=FakeOpenRouter)
    server: TestServer | None = None
    app: web.Application | None = None
    port: int = 0
    update_seq: int = 5000
    pg: object | None = None

    async def start(self, dsn: str | None = None, reset: bool = True, **env) -> "Harness":
        if dsn:
            self.dsn = dsn
            if reset:
                self._reset_schema()
        else:
            self.pgdir = tempfile.mkdtemp(prefix="lunapg-")
            self.pg = pgserver.get_server(self.pgdir, cleanup_mode="delete")
            self.dsn = self.pg.get_uri()
        await self.telegram.start()
        await self.llm.start()
        self.env = {
            "TELEGRAM_BOT_TOKEN": TOKEN,
            "TELEGRAM_API_BASE": self.telegram.base,
            "OPENROUTER_API_KEY": "sk-test",
            "OPENROUTER_BASE_URL": self.llm.base,
            "OPENROUTER_MODEL": "google/gemma-4-31b-it:free",
            "OPENROUTER_FALLBACK_MODELS": "google/gemma-4-26b-a4b-it:free",
            "DATABASE_URL": self.dsn,
            "PUBLIC_URL": "https://luna.example.com",
            "TELEGRAM_WEBHOOK_SECRET": "s3cret",
            "MODE": "webhook",
            "ALLOWED_TELEGRAM_USER_IDS": "777",
            "LOG_LEVEL": "WARNING",
            "LUNA_LLM_TIMEOUT": "10",
        }
        self.env.update({k: str(v) for k, v in env.items()})
        for key, value in self.env.items():
            os.environ[key] = value
        cfg = load_config()
        self.app = build_app(cfg)
        self.server = TestServer(self.app)
        await self.server.start_server()
        self.port = self.server.port
        return self

    def _reset_schema(self) -> None:
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
            conn.execute("CREATE SCHEMA public")

    async def restart(self, **env) -> None:
        """Stop the HTTP app and start a fresh one on the same database."""
        if self.server:
            await self.server.close()
        self.telegram.clear()
        self.env.update({k: str(v) for k, v in env.items()})
        for key, value in self.env.items():
            os.environ[key] = value
        cfg = load_config()
        self.app = build_app(cfg)
        self.server = TestServer(self.app)
        await self.server.start_server()
        self.port = self.server.port

    async def stop(self) -> None:
        if self.server:
            await self.server.close()
        await self.telegram.stop()
        await self.llm.stop()
        try:
            if self.pg is not None:
                self.pg.cleanup()
        except Exception:
            pass

    @property
    def store(self):
        return (self.app or {})["luna"]["store"]

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    async def post_update(self, update: dict, secret: str | None = "s3cret") -> int:
        headers = {}
        if secret is not None:
            headers["X-Telegram-Bot-Api-Secret-Token"] = secret
        async with aiohttp.ClientSession() as session:
            async with session.post(self.url("/telegram/webhook"), json=update, headers=headers) as resp:
                await resp.text()
                return resp.status

    def message_update(self, uid: int, text: str, *, chat_id: int | None = None, first_name: str = "Mahmoud",
                       username: str = "mahmoud", message_id: int | None = None,
                       content_type: str = "text") -> dict:
        self.update_seq += 1
        msg = {
            "message_id": message_id or self.update_seq,
            "from": {"id": uid, "is_bot": False, "first_name": first_name, "username": username,
                     "language_code": "ar"},
            "chat": {"id": chat_id or uid, "type": "private"},
            "date": 1765316000,
        }
        if content_type == "text":
            msg["text"] = text
        else:
            msg[content_type] = [{"file_id": "abc"}]
        return {"update_id": self.update_seq, "message": msg}

    async def say(self, uid: int, text: str, **kwargs) -> str:
        self.telegram.clear()
        status = await self.post_update(self.message_update(uid, text, **kwargs))
        assert status == 200, f"webhook returned {status}"
        return self.telegram.last(kwargs.get("chat_id") or uid)

    async def db_rows(self, sql: str, params: tuple = ()) -> list[tuple]:
        def run():
            with psycopg.connect(self.dsn, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    if cur.description is None:
                        return []
                    return cur.fetchall()

        return await asyncio.get_event_loop().run_in_executor(None, run)

    async def wait_for(self, predicate, timeout: float = 10.0, interval: float = 0.15):
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            value = await predicate()
            if value:
                return value
            await asyncio.sleep(interval)
        return None
