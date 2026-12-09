"""Thin Telegram Bot API client. Base URL is configurable for tests."""
from __future__ import annotations

import asyncio
import logging

import aiohttp

log = logging.getLogger("luna.telegram")


class Telegram:
    def __init__(self, token: str, api_base: str = "https://api.telegram.org", *, timeout: float = 20.0) -> None:
        self.token = token
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout
        self._session: aiohttp.ClientSession | None = None

    async def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.timeout))
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def _url(self, method: str) -> str:
        return f"{self.api_base}/bot{self.token}/{method}"

    async def call(self, method: str, payload: dict | None = None, *, retries: int = 2,
                   timeout: float | None = None) -> dict:
        session = await self.session()
        last: Exception | None = None
        budget = timeout or self.timeout
        for attempt in range(retries + 1):
            try:
                async with session.post(self._url(method), json=payload or {},
                                        timeout=aiohttp.ClientTimeout(total=budget)) as resp:
                    data = await resp.json(content_type=None)
                    if resp.status == 429:
                        retry_after = int((data.get("parameters") or {}).get("retry_after", 2))
                        await asyncio.sleep(min(retry_after, 10))
                        continue
                    if resp.status >= 400:
                        log.warning("telegram %s -> %s %s", method, resp.status, str(data)[:200])
                    return data if isinstance(data, dict) else {}
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                last = exc
                await asyncio.sleep(0.6 * (attempt + 1))
        log.error("telegram %s failed: %s", method, last)
        return {"ok": False, "description": str(last)}

    async def send_message(self, chat_id: int, text: str, **extra) -> bool:
        payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        payload.update(extra)
        data = await self.call("sendMessage", payload)
        return bool(data.get("ok"))

    async def typing(self, chat_id: int) -> None:
        await self.call("sendChatAction", {"chat_id": chat_id, "action": "typing"}, retries=0)

    async def set_webhook(self, url: str, secret: str = "") -> dict:
        payload = {"url": url, "allowed_updates": ["message"], "drop_pending_updates": False}
        if secret:
            payload["secret_token"] = secret
        return await self.call("setWebhook", payload)

    async def delete_webhook(self) -> dict:
        return await self.call("deleteWebhook", {})

    async def get_me(self) -> dict:
        return await self.call("getMe", {}, retries=0)

    async def get_updates(self, offset: int | None = None, timeout: int = 25) -> list[dict]:
        payload = {"timeout": timeout, "allowed_updates": ["message"]}
        if offset is not None:
            payload["offset"] = offset
        # the client deadline must outlast the long poll, or every poll looks like a network error
        data = await self.call("getUpdates", payload, retries=0, timeout=timeout + 15)
        return data.get("result") or []
