"""Update routing: access control, commands, and the conversation turn."""
from __future__ import annotations

import asyncio
import logging
import random

from . import guard, i18n, memory
from .config import Config
from .llm import LLM, LLMError
from .persona import Persona, guard_note_for
from .store import Store
from .telegram import Telegram

log = logging.getLogger("luna.handlers")

MAX_TG_CHARS = 4000
SUMMARY_TRIGGER = 40
SUMMARY_BATCH = 30


class Bot:
    def __init__(self, cfg: Config, store: Store, llm: LLM, tg: Telegram) -> None:
        self.cfg = cfg
        self.store = store
        self.llm = llm
        self.tg = tg
        self.persona = Persona.from_overrides({}, cfg.app_name)
        self._locks: dict[int, asyncio.Lock] = {}
        self._extracting: set[int] = set()
        self._background: set[asyncio.Task] = set()
        self.rng = random.Random()

    # ---- access ----------------------------------------------------------
    async def _allowed(self, uid: int) -> bool:
        if uid in self.cfg.allowed_ids:
            return True
        return await self.store.is_allowed(uid)

    async def _setup_open(self) -> bool:
        """True when nobody has been allowed in yet, so the bot must explain itself."""
        if self.cfg.allowed_ids:
            return False
        return (await self.store.allowed_count()) == 0

    def _lock(self, uid: int) -> asyncio.Lock:
        if uid not in self._locks:
            self._locks[uid] = asyncio.Lock()
        return self._locks[uid]

    # ---- entry -----------------------------------------------------------
    async def handle_update(self, update: dict) -> None:
        msg = update.get("message") or update.get("edited_message")
        if not isinstance(msg, dict):
            return
        await self.handle_message(msg)

    async def handle_message(self, msg: dict) -> None:
        sender = msg.get("from") or {}
        uid = sender.get("id")
        chat = msg.get("chat") or {}
        chat_id = chat.get("id")
        if not isinstance(uid, int) or not isinstance(chat_id, int):
            return

        text = (msg.get("text") or "").strip()
        is_command = text.startswith("/")
        # A command carries no language of its own, so it answers in the language he last used.
        lang = "ar" if is_command else i18n.detect_lang(text, fallback="ar")

        if not await self._allowed(uid):
            if text.startswith("/start") and self.cfg.setup_code:
                parts = text.split()
                if len(parts) > 1 and parts[1].strip() == self.cfg.setup_code:
                    await self.store.claim(uid, note="setup code")
                    await self._send(chat_id, i18n.t(lang, "claim_ok"))
                    await self._start(uid, chat_id, msg, lang, first_time=True)
                    return
                await self._send(chat_id, i18n.t(lang, "claim_bad"))
                return
            if await self._setup_open():
                await self._send(chat_id, i18n.t(lang, "locked").format(id=uid))
                await self.store.log_event("warn", "unauthorised", f"uid={uid} locked")
            else:
                await self.store.log_event("warn", "unauthorised", f"uid={uid} ignored")
            return

        if not text:
            await self._send(chat_id, i18n.t(lang, "media"))
            return

        user = await self.store.ensure_user(uid, sender.get("username"), sender.get("first_name"))
        if is_command:
            lang = user.get("lang") or "ar"
        elif user["lang"] != lang:
            await self.store.set_lang(uid, lang)

        if is_command:
            await self._command(text, user, chat_id, lang, msg)
            return

        if len(text) > 4000:
            await self._send(chat_id, i18n.t(lang, "too_long"))
            return

        await self._converse(user, chat_id, text, lang, msg)

    # ---- commands --------------------------------------------------------
    async def _command(self, text: str, user: dict, chat_id: int, lang: str, msg: dict) -> None:
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        uid = user["tg_user_id"]
        strings = i18n.STRINGS[lang]

        if cmd == "/start":
            first = bool(user.get("created"))
            await self._start(uid, chat_id, msg, lang, first_time=first)
        elif cmd == "/help":
            await self._send(chat_id, i18n.t(lang, "help"))
        elif cmd == "/about":
            await self._send(chat_id, i18n.t(lang, "about"))
        elif cmd == "/reset":
            removed = await self.store.clear_messages(uid)
            await self._send(chat_id, i18n.t(lang, "reset_done"))
            await self.store.log_event("info", "reset", f"uid={uid} messages={removed}")
        elif cmd == "/forget":
            removed = await self.store.clear_memories(uid)
            if removed:
                await self._send(chat_id, i18n.t(lang, "forget_done"))
            else:
                await self._send(chat_id, i18n.t(lang, "nothing_to_forget"))
            await self.store.log_event("info", "forget", f"uid={uid} memories={removed}")
        elif cmd == "/id":
            await self._send(chat_id, i18n.t(lang, "id").format(id=uid))
        else:
            await self._send(chat_id, strings["unknown_cmd"])

    async def _start(self, uid: int, chat_id: int, msg: dict, lang: str, *, first_time: bool) -> None:
        name = (msg.get("from") or {}).get("first_name") or ""
        key = "start_new" if first_time else "start_back"
        text = i18n.t(lang, key).format(name=name or ("حبيبي" if lang == "ar" else "you"))
        await self._send(chat_id, text)

    # ---- the turn --------------------------------------------------------
    async def _converse(self, user: dict, chat_id: int, text: str, lang: str, msg: dict) -> None:
        uid = user["tg_user_id"]
        async with self._lock(uid):
            try:
                await self.tg.typing(chat_id)
                history = await self.store.history(uid, self.cfg.history_limit)
                facts = await self.store.memories(uid, 200)
                picked = memory.score_memories(facts, text, top_k=self.cfg.memory_top_k)
                persona = Persona.from_overrides(
                    {**self.cfg.persona, **(user.get("persona") or {})}, self.cfg.app_name
                )
                note = guard_note_for(text) if guard.is_explicit(text) else ""
                system = persona.system_prompt(
                    memories=[m["content"] for m in picked],
                    profile=memory.profile_line(user),
                    summary=user.get("summary") or "",
                    lang=lang,
                    note=note,
                )
                chat = [{"role": "system", "content": system}]
                for item in history:
                    chat.append({"role": item["role"], "content": item["content"]})
                chat.append({"role": "user", "content": text})

                await self.store.add_message(uid, "user", text, msg.get("message_id"))
                reply = await self._generate(chat, lang)
                await self.store.add_message(uid, "assistant", reply)
                await self.store.touch_memories([m["id"] for m in picked])
                await self._send(chat_id, reply)
            except LLMError as exc:
                log.warning("llm failed for %s: %s", uid, exc)
                await self.store.log_event("error", "llm", str(exc))
                await self._send(chat_id, i18n.t(lang, "model_down"))
            except Exception as exc:  # never leave him without an answer
                log.exception("turn failed")
                await self.store.log_event("error", "turn", repr(exc)[:500])
                await self._send(chat_id, i18n.t(lang, "error"))
            finally:
                task = asyncio.create_task(self._after_turn(uid, lang))
                self._background.add(task)
                task.add_done_callback(self._background.discard)

    async def _generate(self, chat: list[dict], lang: str) -> str:
        strings = i18n.STRINGS[lang]
        reply = await self.llm.chat(chat, temperature=self.cfg.temperature, max_tokens=self.cfg.max_tokens)
        if guard.is_explicit(reply):
            # one retry with a harder instruction, then a canned in-character deflection
            chat = chat + [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": "(stay in character, no explicit content at all)"},
            ]
            try:
                retry = await self.llm.chat(
                    chat, temperature=self.cfg.temperature, max_tokens=self.cfg.max_tokens
                )
                if not guard.is_explicit(retry):
                    return retry
            except LLMError:
                pass
            await self.store.log_event("warn", "guard", "explicit reply blocked")
            return guard.deflect(lang, strings, self.rng)
        return reply

    async def drain(self, timeout: float = 20.0) -> None:
        """Let queued background work finish before shutdown."""
        pending = [t for t in self._background if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=timeout)

    async def _after_turn(self, uid: int, lang: str) -> None:
        """Memory extraction and window compaction, off the reply path."""
        try:
            if self.store.pool is None:
                return
            if self.cfg.memory_enabled and uid not in self._extracting:
                self._extracting.add(uid)
                try:
                    await self._extract(uid)
                finally:
                    self._extracting.discard(uid)
            await self._maybe_summarise(uid)
        except Exception:
            log.exception("after-turn work failed")
            await self.store.log_event("error", "after_turn", "see logs")

    async def _extract(self, uid: int) -> None:
        history = await self.store.history(uid, 6)
        if len(history) < 2:
            return
        user_msg = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
        if len(user_msg) < 8:
            return
        convo = memory.transcript(history[-4:])
        raw = await self.llm.chat(
            [
                {"role": "system", "content": memory.EXTRACT_PROMPT},
                {"role": "user", "content": convo},
            ],
            temperature=0.2,
            max_tokens=300,
        )
        facts = memory.parse_facts(raw)
        if facts:
            added = await self.store.add_memories(uid, facts)
            if added:
                await self.store.log_event("info", "memory", f"uid={uid} added={added}")

    async def _maybe_summarise(self, uid: int) -> None:
        count = await self.store.count_messages(uid)
        if count < SUMMARY_TRIGGER:
            return
        user = await self.store.ensure_user(uid, None, None)
        upto = user.get("summary_upto") or 0
        batch = await self.store.old_messages(uid, upto, SUMMARY_BATCH)
        if len(batch) < SUMMARY_BATCH:
            return
        prior = user.get("summary") or ""
        prompt = memory.SUMMARY_PROMPT
        if prior:
            prompt += f"\n\nExisting summary (merge it in):\n{prior}"
        summary = await self.llm.chat(
            [
                {"role": "system", "content": prompt},
                {"role": "user", "content": memory.transcript(batch)},
            ],
            temperature=0.3,
            max_tokens=400,
        )
        await self.store.set_summary(uid, summary[:2000], batch[-1]["id"])
        await self.store.log_event("info", "summary", f"uid={uid} upto={batch[-1]['id']}")

    # ---- outbound --------------------------------------------------------
    async def _send(self, chat_id: int, text: str) -> None:
        if not text:
            return
        for chunk in _split(text, MAX_TG_CHARS):
            ok = await self.tg.send_message(chat_id, chunk)
            if not ok:
                await self.store.log_event("error", "telegram", f"send failed chat={chat_id}")


def _split(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts = []
    remaining = text
    while len(remaining) > limit:
        cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = remaining.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    if remaining:
        parts.append(remaining)
    return parts
