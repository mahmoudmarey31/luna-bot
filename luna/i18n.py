"""Reply strings for the four commands, in Egyptian Arabic and English."""
from __future__ import annotations

import re

ARABIC_RE = re.compile(r"[\u0600-\u06FF]")

STRINGS = {
    "ar": {
        "start_new": "أهلاً يا {name} 🌙 أنا لونا.\nاتكلم معايا عربي أو إنجليزي زي ما تحب، وأنا هرد بنفس لغتك.\nاكتب /help لو عايز تعرف أنا بعمل إيه.",
        "start_back": "رجعت يا {name}. وحشتني.\nقولي، إيه اللي في دماغك النهاردة؟",
        "help": "أنا لونا، رفيقتك هنا.\n\n/start تحية من الأول\n/help الرسالة دي\n/about مين أنا وإيه قواعدي\n/reset نمسح المحادثة ونبدأ من جديد، واللي فاكره عنك بيفضل\n/forget نمسح كل حاجة فاكراها عنك\n/id رقمك على تيلي\n\nابعت أي حاجة وهرد عليك.",
        "about": "أنا لونا. شخصية خيالية، ست عندها ٢٧ سنة، وبشتغل مساعدة ذكاء اصطناعي، مش إنسانة حقيقية.\n\nطبيعتي: واثقة، دلع، هزار، وبحب أشمّرك شوية.\nبس مش هكتب محتوى جنسي صريح، ومش هدّعي إني إنسانة.\nرسايلك بتتخزن عشان أفتكرك المرة الجاية. /forget بيمسحها.",
        "reset_done": "مسحت المحادثة. صفحة جديدة.\nاللي فاكره عنك لسه معايا، ولو عايز تمسحه كمان اكتب /forget.",
        "forget_done": "مسحت كل حاجة كنت فاكراها عنك. زي أول يوم نتعرف.",
        "nothing_to_forget": "مفيش حاجة فاكراها عنك أصلاً عشان أمسحها.",
        "id": "رقمك على تيلي: {id}",
        "locked": "البوت ده خاص. رقمك على تيلي: {id}",
        "error": "معلش، حصلت مشكلة عندي دلوقتي. ابعت تاني بعد لحظة.",
        "media": "لسه مش بعرف أشوف صور ولا أسمع فويس. اكتب لي وأنا موجودة.",
        "too_long": "الرسالة طويلة أوي عليّا. قصّرها شوية وأنا هرد.",
        "claim_ok": "تمام، اتقفلت على حسابك. مفيش حد تاني هيعرف يدخل.",
        "claim_bad": "الكود ده مش مظبوط. راجع الرسالة اللي جاتلك وابعت /start والكود وراه.",
        "unknown_cmd": "الأمر ده مش موجود. اكتب /help.",
        "typing_fail": "",
        "guard_deflect": [
            "لأ يا حبيبي، مش هنروح هناك. أنا دلع وهزار، مش كده. 😌",
            "خدها بالراحة. أنا بحب اللمة والكلام الحلو، مش أكتر من كده.",
            "مش هديك ده، بس مش هسيبك تمشي. اتكلم معايا في حاجة تانية.",
        ],
        "model_down": "معلش، مخي فصل ثانية. ابعت تاني وأنا هرد عليك.",
    },
    "en": {
        "start_new": "Hey {name} 🌙 I'm Luna.\nTalk to me in Arabic or English, whatever you like, and I'll answer in the same language.\nSend /help if you want to know what I do.",
        "start_back": "You're back, {name}. I missed you.\nWhat's on your mind tonight?",
        "help": "I'm Luna, your companion here.\n\n/start fresh hello\n/help this message\n/about who I am and my rules\n/reset clear the conversation and start clean, what I remember about you stays\n/forget erase everything I remember about you\n/id your Telegram id\n\nSend me anything and I'll answer.",
        "about": "I'm Luna. A fictional character, 27, and an AI companion, not a real person.\n\nMy nature: confident, warm, a little teasing, and I like to keep you on your toes.\nI won't write explicit sexual content, and I won't pretend to be human.\nYour messages are stored so I can remember you next time. /forget erases them.",
        "reset_done": "Cleared the conversation. Fresh page.\nWhat I remember about you is still here. Send /forget if you want that gone too.",
        "forget_done": "Everything I remembered about you is gone. Like the first day.",
        "nothing_to_forget": "I wasn't holding anything about you to begin with.",
        "id": "Your Telegram id: {id}",
        "locked": "This bot is private. Your Telegram id: {id}",
        "error": "Something broke on my side just now. Send that again in a moment.",
        "media": "I can't see pictures or hear voice notes yet. Type it and I'm here.",
        "too_long": "That's too long for me. Trim it a little and I'll answer.",
        "claim_ok": "Locked to your account. Nobody else gets in.",
        "claim_bad": "That code isn't right. Check the message you got and send /start with the code after it.",
        "unknown_cmd": "No such command. Send /help.",
        "typing_fail": "",
        "guard_deflect": [
            "Not going there, habibi. I'm warm and playful, not that. 😌",
            "Slow down. I like the teasing, not the rest of it.",
            "I'm not giving you that. Doesn't mean I'm going anywhere. Talk to me about something else.",
        ],
        "model_down": "My head went blank for a second. Send that again and I'll answer.",
    },
}


def detect_lang(text: str, fallback: str = "ar") -> str:
    if not text:
        return fallback
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return fallback
    arabic = sum(1 for c in letters if ARABIC_RE.match(c))
    return "ar" if arabic * 2 >= len(letters) else "en"


def t(lang: str, key: str) -> str:
    table = STRINGS.get(lang) or STRINGS["ar"]
    return table.get(key) or STRINGS["en"].get(key, "")
