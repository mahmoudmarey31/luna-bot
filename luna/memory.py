"""Memory: what to keep, what to bring back, and how the window is compacted.

Kept deliberately lexical (no embeddings, no pgvector) so it runs on a free
Postgres and stays debuggable. The store keeps every fact; this module decides
which few are worth putting in front of the model on a given turn.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from datetime import datetime, timezone

AR_DIACRITICS = re.compile(r"[\u0617-\u061A\u064B-\u0652\u0670\u06D6-\u06ED]")
TATWEEL = "\u0640"
TOKEN_RE = re.compile(r"[\w\u0600-\u06FF]+", re.UNICODE)

STOPWORDS = {
    # english
    "the", "a", "an", "and", "or", "but", "if", "then", "so", "to", "of", "in", "on", "at", "for",
    "with", "is", "are", "was", "were", "be", "been", "am", "do", "does", "did", "have", "has",
    "had", "i", "you", "he", "she", "it", "we", "they", "me", "my", "your", "his", "her", "its",
    "our", "their", "this", "that", "these", "those", "not", "no", "yes", "from", "about", "what",
    "when", "where", "who", "how", "why", "just", "very", "really", "can", "will", "would", "could",
    "should", "there", "here", "up", "down", "out", "get", "got", "like", "im", "dont", "its",
    # egyptian arabic / arabic
    "انا", "انت", "انتي", "هو", "هي", "احنا", "هم", "في", "من", "على", "عن", "الى", "إلى", "مع",
    "ده", "دي", "دا", "كده", "اللي", "اللى", "مش", "لا", "ايوه", "أيوه", "طب", "يعني", "بس",
    "كان", "كانت", "هو", "ايه", "إيه", "ليه", "ازاي", "إزاي", "فين", "امتى", "إمتى", "لو",
    "عشان", "علشان", "زي", "زيادة", "او", "أو", "و", "ثم", "كل", "شيء", "حاجة", "حاجه", "كمان",
    "بقي", "بقى", "خالص", "اوي", "أوي", "جدا", "جداً", "والله", "يلا", "طيب", "معلش", "بص",
}

EXTRACT_PROMPT = """You are the memory module of a companion bot. Read the exchange and pull out only \
durable facts about the user that would still matter weeks from now.

Rules:
- 0 to 4 items. Empty list is a normal answer.
- A fact must be about him: his life, people, work, tastes, plans, opinions, promises, sensitivities.
- Never store moods of the moment, small talk, or anything the assistant said about itself.
- Write each fact in the language the user used, third person, under 15 words.
- importance: 3 = core identity or a boundary, 2 = useful, 1 = small detail.

Answer with JSON only: {"facts":[{"content":"...","kind":"fact|preference|event|relationship|boundary","importance":1}]}"""

SUMMARY_PROMPT = """Summarise the conversation below for a companion bot's own memory. Keep it under 120 \
words, in the third person, in the language the user mostly used. Keep names, dates, plans, \
promises, tensions and jokes that matter later. No commentary, no headings, just the summary."""


def normalise(text: str) -> str:
    """Arabic-aware normalisation used for dedupe and for token matching."""
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = AR_DIACRITICS.sub("", text).replace(TATWEEL, "")
    text = re.sub("[إأآٱ]", "ا", text)
    text = text.replace("ى", "ي").replace("ة", "ه")
    text = re.sub(r"[^\w\u0600-\u06FF\s]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def tokens(text: str) -> set[str]:
    out = set()
    for raw in TOKEN_RE.findall(normalise(text)):
        if len(raw) < 2:
            continue
        if raw in STOPWORDS:
            continue
        out.add(raw)
    return out


def fact_norm(content: str) -> str:
    return normalise(content)[:200]


def score_memories(
    memories: list[dict], query: str, *, top_k: int = 10, now: datetime | None = None, recent_fill: int = 4
) -> list[dict]:
    """Rank stored facts for this message: what matches, then a little of what is recent and heavy.

    Pure keyword overlap is too brittle for a chat that mixes Arabic and English, so a couple of
    fresh, important facts ride along even when the words do not line up.
    """
    now = now or datetime.now(timezone.utc)
    q = tokens(query)
    scored: list[tuple[float, int, dict]] = []
    for mem in memories:
        overlap = len(q & tokens(mem["content"]))
        created = mem.get("created_at")
        age_days = 0.0
        if isinstance(created, datetime):
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            age_days = max(0.0, (now - created).total_seconds() / 86400.0)
        freshness = 0.6 * math.exp(-age_days / 45.0)
        weight = 0.25 * (mem.get("importance") or 2)
        scored.append((overlap + freshness + weight, overlap, mem))
    scored.sort(key=lambda triple: triple[0], reverse=True)
    picked = [mem for _, overlap, mem in scored if overlap > 0][:top_k]
    if len(picked) < top_k and recent_fill > 0:
        taken = {id(mem) for mem in picked}
        filler = [mem for _, _, mem in scored if id(mem) not in taken][:recent_fill]
        picked.extend(filler)
    return picked[: max(top_k, 1)]


def parse_facts(raw: str) -> list[dict]:
    """Lenient parse of the extractor's answer: some models wrap JSON in prose."""
    if not raw:
        return []
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"```$", "", text).strip()
    data = None
    try:
        data = json.loads(text)
    except ValueError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group(0))
            except ValueError:
                data = None
        if data is None:
            match = re.search(r"\[.*\]", text, re.DOTALL)
            if match:
                try:
                    data = {"facts": json.loads(match.group(0))}
                except ValueError:
                    return []
    if isinstance(data, list):
        data = {"facts": data}
    if not isinstance(data, dict):
        return []
    facts = data.get("facts") or data.get("memories") or []
    out = []
    for item in facts if isinstance(facts, list) else []:
        if isinstance(item, str):
            item = {"content": item}
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or item.get("fact") or "").strip()
        if len(content) < 3 or len(content) > 300:
            continue
        out.append(
            {
                "content": content,
                "kind": str(item.get("kind") or "fact"),
                "importance": item.get("importance") or 2,
                "norm": fact_norm(content),
            }
        )
    return out[:4]


def transcript(messages: list[dict]) -> str:
    lines = []
    for msg in messages:
        who = "Him" if msg["role"] == "user" else "Luna"
        lines.append(f"{who}: {msg['content']}")
    return "\n".join(lines)


def profile_line(user: dict) -> str:
    bits = []
    if user.get("first_name"):
        bits.append(f"Name: {user['first_name']}")
    if user.get("username"):
        bits.append(f"Telegram handle: @{user['username']}")
    bits.append(f"Writes mostly in {'Arabic' if (user.get('lang') or 'ar') == 'ar' else 'English'}")
    return "; ".join(bits)
