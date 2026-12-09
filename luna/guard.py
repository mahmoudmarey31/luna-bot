"""Backstop for the one line the persona will not cross.

The system prompt does the real work. This catches the case where a model
ignores it: a short list of unambiguous explicit terms, word-boundary matched,
in English and Egyptian Arabic. Deliberately narrow so ordinary flirting never
trips it.
"""
from __future__ import annotations

import random
import re

# Unambiguous explicit sexual terms only. Nothing that appears in ordinary flirting.
_EXPLICIT = [
    r"\bsex\b", r"\bsexual\b", r"\bporn\w*", r"\borgasm\w*", r"\bblowjob\w*", r"\bhandjob\w*",
    r"\bcum\w*", r"\bnudes?\b", r"\bmasturbat\w*", r"\bpenis\b", r"\bvagina\b", r"\bcock\b",
    r"\bpussy\b", r"\banal\b", r"\bnsfw\b", r"\bgenital\w*", r"\bnipples?\b",
    r"عضو\s*ذكري", r"عضو\s*أنثوي", r"جنس\s*صريح", r"ممارسة\s*الجنس", r"قذف", r"استمناء",
    r"شهوة\s*جنسية", r"إيلاج", r"مهبل", r"قضيب",
]

_EXPLICIT_RE = re.compile("|".join(_EXPLICIT), re.IGNORECASE)


def is_explicit(text: str) -> bool:
    if not text:
        return False
    return bool(_EXPLICIT_RE.search(text))


def deflect(lang: str, strings: dict, rng: random.Random | None = None) -> str:
    options = strings.get("guard_deflect") or ["Not going there."]
    picker = rng or random
    return picker.choice(options)
