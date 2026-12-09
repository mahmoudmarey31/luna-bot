"""Postgres storage. One connection pool, idempotent schema, retry on drops.

Neon's free tier suspends an idle database, so the first query after a pause
can fail on a dead socket. Every write goes through _retry for that reason.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Sequence

import psycopg
from psycopg_pool import AsyncConnectionPool

log = logging.getLogger("luna.store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    tg_user_id   BIGINT PRIMARY KEY,
    username     TEXT,
    first_name   TEXT,
    lang         TEXT NOT NULL DEFAULT 'ar',
    persona      JSONB NOT NULL DEFAULT '{}'::jsonb,
    summary      TEXT NOT NULL DEFAULT '',
    summary_upto BIGINT NOT NULL DEFAULT 0,
    turns        INTEGER NOT NULL DEFAULT 0,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS messages (
    id            BIGSERIAL PRIMARY KEY,
    tg_user_id    BIGINT NOT NULL REFERENCES users(tg_user_id) ON DELETE CASCADE,
    role          TEXT NOT NULL CHECK (role IN ('user','assistant')),
    content       TEXT NOT NULL,
    tg_message_id BIGINT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_user_idx ON messages (tg_user_id, id DESC);
CREATE TABLE IF NOT EXISTS memories (
    id           BIGSERIAL PRIMARY KEY,
    tg_user_id   BIGINT NOT NULL REFERENCES users(tg_user_id) ON DELETE CASCADE,
    kind         TEXT NOT NULL DEFAULT 'fact',
    content      TEXT NOT NULL,
    norm         TEXT NOT NULL,
    importance   SMALLINT NOT NULL DEFAULT 2,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ,
    UNIQUE (tg_user_id, norm)
);
CREATE TABLE IF NOT EXISTS allowed_users (
    tg_user_id BIGINT PRIMARY KEY,
    claimed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    note       TEXT
);
CREATE TABLE IF NOT EXISTS processed_updates (
    update_id  BIGINT PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS events (
    id     BIGSERIAL PRIMARY KEY,
    ts     TIMESTAMPTZ NOT NULL DEFAULT now(),
    level  TEXT NOT NULL,
    kind   TEXT NOT NULL,
    detail TEXT
);
"""


class StoreClosed(RuntimeError):
    pass


class Store:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.pool: AsyncConnectionPool | None = None

    async def connect(self) -> None:
        self.pool = AsyncConnectionPool(
            self.dsn,
            min_size=1,
            max_size=4,
            open=False,
            timeout=30,
            check=AsyncConnectionPool.check_connection,
            kwargs={"autocommit": True, "prepare_threshold": 0},
        )
        await self.pool.open(wait=True, timeout=45)
        await self.init_schema()

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    async def _retry(self, fn, *args, attempts: int = 3):
        last: Exception | None = None
        for attempt in range(attempts):
            try:
                return await fn(*args)
            except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
                last = exc
                log.warning("db retry %s/%s: %s", attempt + 1, attempts, exc)
                await asyncio.sleep(0.4 * (attempt + 1))
        raise last  # type: ignore[misc]

    async def _exec(self, sql: str, params: Sequence[Any] = ()) -> None:
        if self.pool is None:
            raise StoreClosed("store is closed")

        async def run() -> None:
            async with self.pool.connection() as conn:  # type: ignore[union-attr]
                await conn.execute(sql, params)

        await self._retry(run)

    async def _query(self, sql: str, params: Sequence[Any] = ()) -> list[tuple]:
        if self.pool is None:
            raise StoreClosed("store is closed")

        async def run() -> list[tuple]:
            async with self.pool.connection() as conn:  # type: ignore[union-attr]
                cur = await conn.execute(sql, params)
                return await cur.fetchall()

        return await self._retry(run)

    async def init_schema(self) -> None:
        assert self.pool is not None

        async def run() -> None:
            async with self.pool.connection() as conn:  # type: ignore[union-attr]
                await conn.execute(SCHEMA, prepare=False)

        await self._retry(run, attempts=4)

    # ---- users -----------------------------------------------------------
    async def ensure_user(self, uid: int, username: str | None, first_name: str | None) -> dict:
        rows = await self._query(
            """
            INSERT INTO users (tg_user_id, username, first_name)
            VALUES (%s, %s, %s)
            ON CONFLICT (tg_user_id) DO UPDATE
              SET username = COALESCE(EXCLUDED.username, users.username),
                  first_name = COALESCE(EXCLUDED.first_name, users.first_name),
                  last_seen_at = now()
            RETURNING tg_user_id, username, first_name, lang, persona, summary, summary_upto, turns,
                      (xmax = 0) AS created
            """,
            (uid, username, first_name),
        )
        row = rows[0]
        return {
            "tg_user_id": row[0],
            "username": row[1],
            "first_name": row[2],
            "lang": row[3],
            "persona": row[4] or {},
            "summary": row[5] or "",
            "summary_upto": row[6] or 0,
            "turns": row[7] or 0,
            "created": row[8],
        }

    async def set_lang(self, uid: int, lang: str) -> None:
        await self._exec("UPDATE users SET lang = %s, last_seen_at = now() WHERE tg_user_id = %s", (lang, uid))

    async def set_persona(self, uid: int, persona: dict) -> None:
        from psycopg.types.json import Jsonb

        await self._exec("UPDATE users SET persona = %s WHERE tg_user_id = %s", (Jsonb(persona), uid))

    async def bump_turns(self, uid: int) -> int:
        rows = await self._query(
            "UPDATE users SET turns = turns + 1 WHERE tg_user_id = %s RETURNING turns", (uid,)
        )
        return rows[0][0] if rows else 0

    async def set_summary(self, uid: int, summary: str, upto: int) -> None:
        await self._exec(
            "UPDATE users SET summary = %s, summary_upto = %s WHERE tg_user_id = %s", (summary, upto, uid)
        )

    # ---- messages --------------------------------------------------------
    async def add_message(self, uid: int, role: str, content: str, tg_message_id: int | None = None) -> int:
        rows = await self._query(
            "INSERT INTO messages (tg_user_id, role, content, tg_message_id) VALUES (%s, %s, %s, %s) RETURNING id",
            (uid, role, content, tg_message_id),
        )
        return rows[0][0]

    async def history(self, uid: int, limit: int = 14) -> list[dict]:
        rows = await self._query(
            "SELECT id, role, content FROM messages WHERE tg_user_id = %s ORDER BY id DESC LIMIT %s",
            (uid, limit),
        )
        return [{"id": r[0], "role": r[1], "content": r[2]} for r in reversed(rows)]

    async def count_messages(self, uid: int) -> int:
        rows = await self._query("SELECT count(*) FROM messages WHERE tg_user_id = %s", (uid,))
        return int(rows[0][0])

    async def old_messages(self, uid: int, upto_id: int, limit: int = 40) -> list[dict]:
        rows = await self._query(
            "SELECT id, role, content FROM messages WHERE tg_user_id = %s AND id > %s ORDER BY id ASC LIMIT %s",
            (uid, upto_id, limit),
        )
        return [{"id": r[0], "role": r[1], "content": r[2]} for r in rows]

    async def clear_messages(self, uid: int) -> int:
        rows = await self._query("DELETE FROM messages WHERE tg_user_id = %s RETURNING id", (uid,))
        await self._exec("UPDATE users SET summary = '', summary_upto = 0 WHERE tg_user_id = %s", (uid,))
        return len(rows)

    # ---- memories --------------------------------------------------------
    async def add_memories(self, uid: int, items: list[dict]) -> int:
        added = 0
        for item in items:
            content = (item.get("content") or "").strip()
            norm = (item.get("norm") or "").strip()
            if not content or not norm:
                continue
            kind = (item.get("kind") or "fact").strip().lower()
            if kind not in ("fact", "preference", "event", "relationship", "boundary"):
                kind = "fact"
            try:
                importance = int(item.get("importance") or 2)
            except (TypeError, ValueError):
                importance = 2
            importance = max(1, min(3, importance))
            rows = await self._query(
                """
                INSERT INTO memories (tg_user_id, kind, content, norm, importance)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (tg_user_id, norm) DO NOTHING
                RETURNING id
                """,
                (uid, kind, content[:500], norm[:200], importance),
            )
            added += len(rows)
        return added

    async def memories(self, uid: int, limit: int = 200) -> list[dict]:
        rows = await self._query(
            """
            SELECT id, kind, content, importance, created_at, last_used_at
            FROM memories WHERE tg_user_id = %s ORDER BY id DESC LIMIT %s
            """,
            (uid, limit),
        )
        return [
            {
                "id": r[0],
                "kind": r[1],
                "content": r[2],
                "importance": r[3],
                "created_at": r[4],
                "last_used_at": r[5],
            }
            for r in rows
        ]

    async def touch_memories(self, ids: list[int]) -> None:
        if not ids:
            return
        await self._exec("UPDATE memories SET last_used_at = now() WHERE id = ANY(%s)", (ids,))

    async def clear_memories(self, uid: int) -> int:
        rows = await self._query("DELETE FROM memories WHERE tg_user_id = %s RETURNING id", (uid,))
        return len(rows)

    async def count_memories(self, uid: int) -> int:
        rows = await self._query("SELECT count(*) FROM memories WHERE tg_user_id = %s", (uid,))
        return int(rows[0][0])

    # ---- access control --------------------------------------------------
    async def is_allowed(self, uid: int) -> bool:
        rows = await self._query("SELECT 1 FROM allowed_users WHERE tg_user_id = %s", (uid,))
        return bool(rows)

    async def claim(self, uid: int, note: str = "") -> bool:
        rows = await self._query(
            "INSERT INTO allowed_users (tg_user_id, note) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING tg_user_id",
            (uid, note[:200]),
        )
        return bool(rows)

    async def allowed_count(self) -> int:
        rows = await self._query("SELECT count(*) FROM allowed_users")
        return int(rows[0][0])

    # ---- update dedupe ---------------------------------------------------
    async def mark_update(self, update_id: int) -> bool:
        rows = await self._query(
            "INSERT INTO processed_updates (update_id) VALUES (%s) ON CONFLICT DO NOTHING RETURNING update_id",
            (update_id,),
        )
        return bool(rows)

    # ---- events / health -------------------------------------------------
    async def log_event(self, level: str, kind: str, detail: str) -> None:
        try:
            await self._exec(
                "INSERT INTO events (level, kind, detail) VALUES (%s, %s, %s)",
                (level[:10], kind[:60], (detail or "")[:2000]),
            )
        except Exception:  # logging must never take the bot down
            log.exception("could not write event")

    async def health(self) -> dict:
        rows = await self._query("SELECT count(*) FROM users")
        mem = await self._query("SELECT count(*) FROM memories")
        err = await self._query(
            "SELECT count(*) FROM events WHERE level = 'error' AND ts > now() - interval '24 hours'"
        )
        return {"users": int(rows[0][0]), "memories": int(mem[0][0]), "errors_24h": int(err[0][0])}
