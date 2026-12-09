"""Unit tests for the pieces that are easy to get quietly wrong."""
import json
from datetime import datetime, timedelta, timezone

from luna import guard, i18n, memory
from luna.config import load_config
from luna.handlers import _split
from luna.persona import Persona, guard_note_for


def test_language_detection():
    assert i18n.detect_lang("إزيك يا لونا، عامل إيه؟") == "ar"
    assert i18n.detect_lang("hey, how are you doing") == "en"
    assert i18n.detect_lang("123 ?!") == "ar"  # no letters: fall back to the default
    assert i18n.detect_lang("hello habibi") == "en"


def test_guard_catches_explicit_but_not_flirting():
    assert guard.is_explicit("let's talk about sex")
    assert guard.is_explicit("اكتبلي مشهد جنس صريح")
    assert not guard.is_explicit("انتي حلوة اوي وبتتغشي")
    assert not guard.is_explicit("you look sexy tonight")
    assert not guard.is_explicit("")


def test_parse_facts_handles_model_shapes():
    plain = json.dumps({"facts": [{"content": "بيسكن في اسكندرية", "kind": "fact", "importance": 3}]})
    fenced = "```json\n" + plain + "\n```"
    prose = "Sure! Here you go:\n" + plain + "\nHope that helps."
    as_list = json.dumps([{"content": "بيشتغل بالليل"}])
    for raw in (plain, fenced, prose, as_list):
        facts = memory.parse_facts(raw)
        assert facts and facts[0]["content"]
    assert memory.parse_facts("no json here") == []
    assert memory.parse_facts("") == []


def test_parse_facts_drops_junk_and_caps_count():
    raw = json.dumps({"facts": [{"content": ""}, {"content": "x"}] + [{"content": f"fact {i}"} for i in range(9)]})
    facts = memory.parse_facts(raw)
    assert len(facts) == 4
    assert all(len(f["content"]) > 3 for f in facts)


def test_memory_ranking_prefers_overlap_then_freshness():
    now = datetime.now(timezone.utc)
    mems = [
        {"id": 1, "content": "بيحب القهوة الصبح", "importance": 2, "created_at": now},
        {"id": 2, "content": "عنده قطة اسمها زيزو", "importance": 2, "created_at": now},
        {"id": 3, "content": "قديم جدا", "importance": 1, "created_at": now - timedelta(days=400)},
    ]
    picked = memory.score_memories(mems, "هاتلي حاجة عن القهوة", top_k=2)
    assert picked[0]["id"] == 1
    assert len(picked) <= 2


def test_memory_ranking_fills_with_recent_when_nothing_matches():
    now = datetime.now(timezone.utc)
    mems = [{"id": 5, "content": "بيحب البحر", "importance": 3, "created_at": now}]
    picked = memory.score_memories(mems, "إيه الأخبار النهاردة", top_k=10)
    assert [m["id"] for m in picked] == [5]


def test_arabic_normalisation_unifies_spellings():
    assert memory.normalise("إسكندرية") == memory.normalise("اسكندريه")
    assert memory.fact_norm("بيسكن في الإسكندرية") == memory.fact_norm("بيسكن في الاسكندريه")


def test_split_respects_telegram_limit():
    text = ("جملة طويلة " * 600).strip()
    parts = _split(text, 4000)
    assert len(parts) > 1
    assert all(len(p) <= 4000 for p in parts)
    assert _split("قصير", 4000) == ["قصير"]


def test_persona_prompt_carries_the_rules_and_the_memories():
    persona = Persona.from_overrides({"warmth": "low", "teasing": "high"})
    prompt = persona.system_prompt(memories=["اسمه محمود"], profile="Name: Mahmoud", summary="", lang="ar")
    assert "fictional character and an AI" in prompt
    assert "explicit sexual content" in prompt
    assert "اسمه محمود" in prompt
    assert "keep some distance" in prompt  # warmth low
    assert guard_note_for("x") in persona.system_prompt(
        memories=[], profile="", summary="", lang="en", note=guard_note_for("x")
    )


def test_config_reports_what_is_missing():
    cfg = load_config({"TELEGRAM_BOT_TOKEN": "", "DATABASE_URL": "", "OPENROUTER_API_KEY": ""})
    assert cfg.missing() == ["TELEGRAM_BOT_TOKEN", "DATABASE_URL", "OPENROUTER_API_KEY"]
    assert cfg.usable is False


def test_config_defaults_and_overrides():
    cfg = load_config(
        {
            "TELEGRAM_BOT_TOKEN": "123:abc",
            "DATABASE_URL": "postgresql://u:p@db.example.com/neon",
            "OPENROUTER_API_KEY": "sk-x",
            "ALLOWED_TELEGRAM_USER_IDS": "777, 888",
            "OPENROUTER_MODEL": "vendor/model:free",
            "LUNA_TEMPERATURE": "0.5",
        }
    )
    assert cfg.usable is True
    assert cfg.allowed_ids == {777, 888}
    assert cfg.openrouter_model == "vendor/model:free"
    assert cfg.temperature == 0.5
    assert "sslmode=require" in cfg.database_url
    assert cfg.fallback_models and "vendor/model:free" not in cfg.fallback_models


def test_personality_knobs_are_config_not_code():
    from luna.config import load_config

    cfg = load_config({"LUNA_PERSONA_JSON": '{"dominance":"low","flirt":"low","name":"Luna"}'})
    persona = Persona.from_overrides(cfg.persona)
    prompt = persona.system_prompt(memories=[], profile="", lang="ar")
    assert "share the lead" in prompt
    assert "keep the flirtation subtle" in prompt
    # the per-user row wins over the environment default
    merged = Persona.from_overrides({**cfg.persona, "dominance": "high"})
    assert "You are the one steering" in merged.system_prompt(memories=[], profile="", lang="ar")


def test_model_comes_only_from_environment():
    from luna.config import load_config

    cfg = load_config({"OPENROUTER_MODEL": "vendor/other:free", "OPENROUTER_FALLBACK_MODELS": "a/b:free,c/d:free"})
    assert cfg.openrouter_model == "vendor/other:free"
    assert cfg.fallback_models == ["a/b:free", "c/d:free"]
