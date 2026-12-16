"""Understand ordinary sentences by turning them into one of the bot's own commands (GitHub Models, free; or Gemini if a key is set).

Only the person's message, their OWN course names and today's date are sent. The model can only choose from a fixed
list of harmless commands, which are then run for that same person, so it can never reach anyone else's data.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import date
from typing import List, Optional

import httpx

log = logging.getLogger("nlu")
MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
SIMPLE = {"today", "tomorrow", "week", "undo", "limits", "checkin", "leaves", "condonations"}
MISSED = re.compile(r"^missed [a-z0-9 &'.,()/-]{2,80}?( \d{4}-\d{2}-\d{2})?( \d{1,2} classes)?$", re.I)

PROMPT = """You are the brain of a student's class-timetable Telegram bot. Today is {today} ({weekday}).
The student's courses: {courses}.
Turn their message into ONE command for the bot. Reply with JSON only: {{"command": "...", "reply": "..."}}
Commands:
- "today", "tomorrow", "week": they ask what classes they have (today / tomorrow / the coming days)
- "leaves": they ask about leaves they took or how many are left; "condonations": about condonation
- "missed <course name exactly as listed> <YYYY-MM-DD> [N classes]": they say they missed, skipped or were absent from a class (convert words like yesterday/Monday into the date; omit the date if they mean today; add "N classes" only if more than 1)
- "undo": they want to undo or remove the last leave they logged
- "limits": they want to change how many leaves they are allowed
- "none": anything else, such as greetings, thanks or questions about you. Then put a short friendly answer (max 2 sentences, plain text) in "reply" and mention that they can type "missed" or ask about their classes.
Never invent a course that is not in the list. "reply" may be empty when command is not "none".
Student's message: {text}"""


def enabled() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY"))


def _ask(prompt: str) -> Optional[str]:
    r = httpx.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent",
        headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
        json={"contents": [{"parts": [{"text": prompt}]}],
              "generationConfig": {"responseMimeType": "application/json", "temperature": 0}},
        timeout=20)
    r.raise_for_status()
    return r.json()["candidates"][0]["content"]["parts"][0]["text"]


_Q = r"(\?|\b(what|which|when|how|show|list|tell|any|do i|am i|can you|could you|give|display|check|see|view|my)\b)"


EDIT = re.compile(r"^(edit|change|fix|correct|update|modify|review)( my)?( the)?( attendance| leaves?| absences?| misses)?( for| of| on)?\b|"
                  r"\b(edit|change|fix|correct|update|modify)\b.*\b(attendance|absence|leave entry|past (day|leave)s?)\b|"
                  r"\battendance\b.*\b(edit|change|fix|correct|wrong|mistake)\b|^attendance$", re.I)


def is_edit(text: str) -> bool:
    t = " ".join(text.lower().split())
    return len(t) <= 120 and bool(EDIT.search(t)) and not re.search(r"\blimits?\b", t)


def rules(text: str) -> Optional[dict]:
    """Free, offline understanding of everyday questions and chit-chat. None = not sure (fall through)."""
    t = " ".join(text.lower().split())
    if not t or len(t) > 200:
        return None
    has_q = bool(re.search(_Q, t))
    past_miss = bool(re.search(r"\b(i|i'?ve|ive|we)\b.*\b(missed|skipped|bunked|took|was absent|wasn'?t|was not|didn'?t (attend|go|come)|did not (attend|go|come))\b", t))
    if re.search(r"\bcondon", t) and not past_miss:
        return {"command": "condonations", "reply": ""}
    if re.search(r"\b(leaves?|absences?|attendance|bunks?)\b", t) and has_q and not past_miss:
        return {"command": "leaves", "reply": ""}
    if re.search(r"\b(undo|remove|delete|cancel|revert)\b", t) and re.search(r"\b(last|previous|latest|that|it|mistake)\b", t):
        return {"command": "undo", "reply": ""}
    if re.search(r"\b(change|set|update|edit|reset)\b.*\blimits?\b|\blimits?\b.*\b(change|update|wrong)\b", t):
        return {"command": "limits", "reply": ""}
    if re.search(r"\b(timetable|time table|schedule|classes|class|lectures?|sessions?|lessons?|free|anything|plans?)\b", t) and has_q and not past_miss \
            or (has_q and not past_miss and re.search(r"\b(tomorrow|today|this week|next week|rest of the week)\b", t)
                and not re.search(r"\b(leaves?|condon\w*|undo)\b", t)):
        if "tomorrow" in t:
            return {"command": "tomorrow", "reply": ""}
        if re.search(r"\b(week|upcoming|next few days|coming days|rest of)\b", t):
            return {"command": "week", "reply": ""}
        return {"command": "today", "reply": ""}
    if re.fullmatch(r"(hi+|hello+|hey+|hola|yo|namaste|good (morning|afternoon|evening|night))( there| bot)?[!. ]*", t):
        return {"command": "none", "reply": "Hi! Ask me about your classes (for example \"what do I have tomorrow?\"), or tell me if you missed one."}
    if re.fullmatch(r"(thanks?|thank you|thx|ty|cheers|ok+|okay|k|cool|great|nice|got it|perfect|awesome)( a lot| so much| bot)?[!. ]*", t):
        return {"command": "none", "reply": "You're welcome!"}
    if re.search(r"\b(help|what can you do|how do(es)? this work|commands)\b", t):
        return {"command": "none", "reply": ""}
    return None


def interpret(text: str, course_names: List[str], today: date, ask=_ask) -> Optional[dict]:
    """-> {"command": str, "reply": str} with a validated command, or None if unavailable/unsure."""
    r = rules(text)
    if r is not None:
        return r
    if not enabled() and ask is _ask:
        return None
    try:
        raw = ask(PROMPT.format(today=today.isoformat(), weekday=today.strftime("%A"),
                                courses="; ".join(course_names) or "(none yet)", text=json.dumps(text[:500])))
        data = json.loads(raw)
        cmd = str(data.get("command", "none")).strip()
        reply = str(data.get("reply", ""))[:400]
    except Exception as e:
        log.warning("nlu failed: %s", type(e).__name__)
        return None
    if cmd in SIMPLE or cmd == "none":
        return {"command": cmd, "reply": reply}
    if MISSED.match(cmd):
        return {"command": cmd, "reply": reply}
    return {"command": "none", "reply": reply}
