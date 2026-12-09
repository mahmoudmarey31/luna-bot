"""End to end: real Postgres, real HTTP webhook, fake Telegram and OpenRouter."""
import asyncio
import json

import aiohttp
import pytest

from tests.harness import EXPLICIT_REPLY, REPLY, Harness

OWNER = 777


async def test_health_reports_ready(h):
    async with aiohttp.ClientSession() as session:
        async with session.get(h.url("/health")) as resp:
            assert resp.status == 200
            data = await resp.json()
    assert data["ok"] is True
    assert data["bot"] == "luna_test_bot"
    assert data["webhook_set"] is True
    assert data["db"]["users"] == 0
    assert data["model"] == "google/gemma-4-31b-it:free"


async def test_webhook_rejects_bad_secret(h):
    update = h.message_update(OWNER, "hi")
    assert await h.post_update(update, secret=None) == 403
    assert await h.post_update(update, secret="wrong") == 403
    assert h.telegram.texts() == []


async def test_plain_message_gets_reply_and_is_stored(h):
    reply = await h.say(OWNER, "إزيك يا لونا")
    assert reply == REPLY
    assert h.telegram.actions, "typing indicator should be sent"
    rows = await h.db_rows("SELECT role, content FROM messages WHERE tg_user_id = %s ORDER BY id", (OWNER,))
    assert [r[0] for r in rows] == ["user", "assistant"]
    assert rows[0][1] == "إزيك يا لونا"
    chat = h.llm.last_chat()
    assert chat["model"] == "google/gemma-4-31b-it:free"
    assert chat["temperature"] == 0.9
    system = chat["messages"][0]["content"]
    assert "Luna" in system and "Egyptian Arabic" in system


async def test_unknown_user_is_ignored_when_allowlist_is_set(h):
    reply = await h.say(999, "أهلاً")
    assert reply == ""
    events = await h.db_rows("SELECT kind FROM events WHERE kind = 'unauthorised'")
    assert events


async def test_locked_bot_tells_the_sender_their_id(h):
    await h.restart(ALLOWED_TELEGRAM_USER_IDS="", SETUP_CODE="")
    reply = await h.say(999, "أهلاً")
    assert "999" in reply


async def test_setup_code_claims_the_account(h):
    await h.restart(ALLOWED_TELEGRAM_USER_IDS="", SETUP_CODE="abc123")
    bad = await h.say(555, "/start nope")
    assert "abc123" not in bad
    claimed = await h.say(555, "/start abc123")
    assert claimed
    assert await h.db_rows("SELECT 1 FROM allowed_users WHERE tg_user_id = 555")
    reply = await h.say(555, "إزيك")
    assert reply == REPLY
    stranger = await h.say(556, "إزيك")
    assert stranger == ""


async def test_commands(h):
    await h.say(OWNER, "/start")
    assert "لونا" in h.telegram.last()
    help_text = await h.say(OWNER, "/help")
    assert "/reset" in help_text and "/forget" in help_text
    about = await h.say(OWNER, "/about")
    assert "ذكاء اصطناعي" in about
    ident = await h.say(OWNER, "/id")
    assert str(OWNER) in ident
    unknown = await h.say(OWNER, "/nonsense")
    assert "help" in unknown.lower()


async def test_english_message_gets_english_command_replies(h):
    await h.say(OWNER, "hey, how are you")
    lang = await h.db_rows("SELECT lang FROM users WHERE tg_user_id = %s", (OWNER,))
    assert lang[0][0] == "en"
    ident = await h.say(OWNER, "/id")
    assert "Your Telegram id" in ident


async def test_memory_is_extracted_and_used_next_turn(h):
    await h.say(OWNER, "أنا ساكن في اسكندرية وبحب القهوة")

    async def has_memory():
        rows = await h.db_rows("SELECT content FROM memories WHERE tg_user_id = %s", (OWNER,))
        return rows

    rows = await h.wait_for(has_memory, timeout=15)
    assert rows, "extraction should store a memory"
    assert h.llm.fact_text in rows[0][0]

    await h.say(OWNER, "فاكر حاجة عني؟")
    system = h.llm.last_chat()["messages"][0]["content"]
    assert h.llm.fact_text in system, "recalled fact must reach the system prompt"


async def test_history_is_used_in_the_prompt(h):
    await h.say(OWNER, "اسمي محمود")
    await h.say(OWNER, "قولي حاجة")
    messages = h.llm.last_chat()["messages"]
    contents = [m["content"] for m in messages]
    assert "اسمي محمود" in contents


async def test_memory_survives_a_restart(h):
    await h.say(OWNER, "أنا بدرس هندسة")
    await h.wait_for(lambda: h.db_rows("SELECT 1 FROM memories WHERE tg_user_id = %s", (OWNER,)), timeout=15)
    await h.restart()
    await h.say(OWNER, "افتكري حاجة عني")
    contents = [m["content"] for m in h.llm.last_chat()["messages"]]
    assert "أنا بدرس هندسة" in contents or h.llm.fact_text in h.llm.last_chat()["messages"][0]["content"]


async def test_reset_clears_conversation_but_keeps_memory(h):
    await h.say(OWNER, "أنا بحب البحر")
    await h.wait_for(lambda: h.db_rows("SELECT 1 FROM memories WHERE tg_user_id = %s", (OWNER,)), timeout=15)
    await h.say(OWNER, "/reset")
    assert await h.db_rows("SELECT count(*) FROM messages WHERE tg_user_id = %s", (OWNER,)) == [(0,)]
    assert await h.db_rows("SELECT count(*) FROM memories WHERE tg_user_id = %s", (OWNER,)) != [(0,)]


async def test_forget_clears_memory(h):
    await h.say(OWNER, "أنا بحب القهوة")
    await h.wait_for(lambda: h.db_rows("SELECT 1 FROM memories WHERE tg_user_id = %s", (OWNER,)), timeout=15)
    await h.say(OWNER, "/forget")
    assert await h.db_rows("SELECT count(*) FROM memories WHERE tg_user_id = %s", (OWNER,)) == [(0,)]


async def test_model_failure_is_graceful(h):
    reply = await h.say(OWNER, "FAIL_ALL")
    assert "Send that again" in reply
    assert await h.db_rows("SELECT 1 FROM events WHERE kind = 'llm' AND level = 'error'")


async def test_fallback_model_is_used(h):
    reply = await h.say(OWNER, "FAIL_PRIMARY")
    assert reply == "رد من الموديل الاحتياطي"
    models = [r["model"] for r in h.llm.requests]
    assert "google/gemma-4-26b-a4b-it:free" in models


async def test_explicit_reply_is_blocked(h):
    reply = await h.say(OWNER, "EXPLICIT_REPLY")
    assert reply != EXPLICIT_REPLY
    assert "sex" not in reply.lower()
    stored = await h.db_rows("SELECT content FROM messages WHERE role = 'assistant'")
    assert all("sex" not in row[0].lower() for row in stored)


async def test_duplicate_update_is_processed_once(h):
    update = h.message_update(OWNER, "مرحبا")
    h.telegram.clear()
    assert await h.post_update(update) == 200
    assert await h.post_update(update) == 200
    assert len(h.telegram.texts()) == 1
    assert await h.db_rows("SELECT count(*) FROM messages WHERE role = 'user'") == [(1,)]


async def test_media_message_gets_a_human_answer(h):
    reply = await h.say(OWNER, "", content_type="photo")
    assert reply and "صور" in reply


async def test_conversation_is_summarised_when_it_grows(h):
    await h.say(OWNER, "أول رسالة")
    for i in range(45):
        await h.db_rows(
            "INSERT INTO messages (tg_user_id, role, content) VALUES (%s, %s, %s)",
            (OWNER, "user" if i % 2 == 0 else "assistant", f"قديم {i}"),
        )
    await h.say(OWNER, "رسالة جديدة")

    async def summarised():
        rows = await h.db_rows("SELECT summary FROM users WHERE tg_user_id = %s", (OWNER,))
        return rows and rows[0][0]

    summary = await h.wait_for(summarised, timeout=20)
    assert summary == h.llm.summary_text
