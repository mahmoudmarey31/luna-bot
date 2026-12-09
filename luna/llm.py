"""OpenRouter client: one place that talks to the model, with fallbacks."""
from __future__ import annotations

import asyncio
import json
import logging

import aiohttp

log = logging.getLogger("luna.llm")


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        fallbacks: list[str] | None = None,
        *,
        timeout: float = 40.0,
        retries: int = 2,
        session: aiohttp.ClientSession | None = None,
        app_url: str = "https://github.com/luna-companion/luna",
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.fallbacks = [m for m in (fallbacks or []) if m and m != model]
        self.timeout = timeout
        self.retries = max(0, retries)
        self._session = session
        self.app_url = app_url
        self.last_model_used: str | None = None
        self.calls = 0
        self.failures = 0

    async def _session_or_new(self) -> tuple[aiohttp.ClientSession, bool]:
        if self._session is not None and not self._session.closed:
            return self._session, False
        return aiohttp.ClientSession(), True

    def models(self) -> list[str]:
        return [self.model] + self.fallbacks

    async def chat(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.9,
        max_tokens: int = 400,
        timeout: float | None = None,
    ) -> str:
        """Try the primary model, then each fallback. Raise LLMError if all fail."""
        errors: list[str] = []
        for model in self.models():
            for attempt in range(self.retries + 1):
                try:
                    text = await self._once(
                        model, messages, temperature=temperature, max_tokens=max_tokens,
                        timeout=timeout or self.timeout,
                    )
                    self.last_model_used = model
                    return text
                except _Retryable as exc:
                    errors.append(f"{model}: {exc}")
                    log.warning("model %s attempt %s failed: %s", model, attempt + 1, exc)
                    if attempt < self.retries:
                        await asyncio.sleep(1.0 + attempt)
                except _Fatal as exc:
                    errors.append(f"{model}: {exc}")
                    log.warning("model %s unusable: %s", model, exc)
                    break
        self.failures += 1
        raise LLMError("; ".join(errors[-3:]) or "no model available")

    async def _once(
        self, model: str, messages: list[dict], *, temperature: float, max_tokens: int, timeout: float
    ) -> str:
        if not self.api_key:
            raise _Fatal("OPENROUTER_API_KEY is not set")
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": self.app_url,
            "X-Title": "Luna",
        }
        session, created = await self._session_or_new()
        try:
            async with session.post(
                f"{self.base_url}/chat/completions", json=payload, headers=headers,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                body = await resp.text()
                self.calls += 1
                if resp.status in (429, 500, 502, 503, 504, 408, 409):
                    raise _Retryable(f"HTTP {resp.status}: {body[:200]}")
                if resp.status == 402:
                    raise _Fatal(f"HTTP 402 credits: {body[:200]}")
                if resp.status in (400, 401, 403, 404):
                    raise _Fatal(f"HTTP {resp.status}: {body[:200]}")
                if resp.status >= 400:
                    raise _Retryable(f"HTTP {resp.status}: {body[:200]}")
                try:
                    data = json.loads(body)
                except ValueError as exc:
                    raise _Retryable(f"bad json: {exc}") from exc
                if isinstance(data, dict) and data.get("error"):
                    raise _Retryable(f"api error: {str(data['error'])[:200]}")
                choices = (data or {}).get("choices") or []
                if not choices:
                    raise _Retryable("empty choices")
                message = choices[0].get("message") or {}
                content = message.get("content")
                if isinstance(content, list):  # some providers return parts
                    content = "".join(
                        part.get("text", "") for part in content if isinstance(part, dict)
                    )
                text = (content or "").strip()
                if not text:
                    raise _Retryable("empty content")
                return text
        except asyncio.TimeoutError as exc:
            raise _Retryable(f"timeout after {timeout}s") from exc
        except aiohttp.ClientError as exc:
            raise _Retryable(f"network: {exc}") from exc
        finally:
            if created:
                await session.close()


class _Retryable(RuntimeError):
    pass


class _Fatal(RuntimeError):
    pass
