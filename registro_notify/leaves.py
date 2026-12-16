"""Understand 'I missed X class' messages and match them to the person's own courses."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import List, Optional, Tuple

INTENT = re.compile(r"\b(missed|miss|absent|leave|skipped|skip|bunked|bunk|didn'?t attend|did not attend|"
                    r"not attend(?:ed)?|couldn'?t attend|could not attend|took (?:a )?leave|off|"
                    r"wasn'?t (?:in|at|there|present|around|able)|was not (?:in|at|there|present|around)|"
                    r"weren'?t (?:in|at|there)|didn'?t (?:go|come|show)|did not (?:go|come|show)|not present|"
                    r"couldn'?t make it|could not make it|no[- ]show)\b", re.I)
STOP = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "wasn", "weren",
        "there", "present", "around", "absent", "no", "show", "make", "able", "go", "come", "a", "an", "the", "of", "and", "to", "in", "on", "for", "my", "i", "class", "classes", "session",
        "sessions", "lecture", "lectures", "course", "today", "yesterday", "was", "were", "am", "is", "had",
        "have", "has", "from", "at", "by", "with", "didn", "t", "not", "did", "attend", "attended", "couldn",
        "could", "took", "taken", "todays", "last", "night", "morning", "evening", "one", "also", "too",
        "introduction", "fundamentals", "intro"}
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _tokens(text: str) -> List[str]:
    return [t for t in re.findall(r"[a-z0-9]+", text.lower())]


def has_leave_intent(text: str) -> bool:
    return bool(INTENT.search(text))


def parse_count(text: str) -> int:
    m = re.search(r"\b(\d{1,2})\s*(?:x|times|classes|class|sessions|session|lectures|lecture)\b", text, re.I)
    if m:
        return max(1, min(int(m.group(1)), 10))
    if re.search(r"\b(twice|two)\b", text, re.I):
        return 2
    if re.search(r"\b(thrice|three)\b", text, re.I):
        return 3
    return 1


def parse_day(text: str, today: date) -> date:
    t = text.lower()
    if "day before yesterday" in t:
        return today - timedelta(days=2)
    if "yesterday" in t or "last night" in t:
        return today - timedelta(days=1)
    wd = re.search(r"\b(mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?\b", t)
    if wd and not re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", t):
        idx = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].index(wd.group(1)[:3])
        back = (today.weekday() - idx) % 7
        return today - timedelta(days=back)          # the most recent such weekday (today counts)
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", t) or None
    if m:
        d, mon = int(m.group(1)), MONTHS[m.group(2)]
    else:
        m2 = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?\b", t)
        if not m2:
            return today
        mon, d = MONTHS[m2.group(1)], int(m2.group(2))
    try:
        cand = date(today.year, mon, d)
    except ValueError:
        return today
    return cand if cand <= today + timedelta(days=1) else date(today.year - 1, mon, d)


def match_courses(text: str, courses: List[dict]) -> List[dict]:
    """Best-matching course(s) from the person's OWN course list. >1 result means ambiguous."""
    low = text.lower()
    # exact code mention wins outright
    for c in courses:
        code = str(c.get("code", "")).lower()
        if code and re.search(rf"\b{re.escape(code)}\b", low):
            return [c]
    # exact full-name mention
    for c in courses:
        name = c["course_name"].strip().lower()
        if name and name in low:
            return [c]
    # token overlap (prefix-tolerant for 4+ letter words)
    qt = [t for t in _tokens(low) if t not in STOP and not t.isdigit() and t not in MONTHS and not INTENT.fullmatch(t)]
    qt = [t for t in qt if not re.fullmatch(r"\d+(st|nd|rd|th)", t)]
    if not qt:
        return []
    scored: List[Tuple[int, dict]] = []
    for c in courses:
        ct = set(_tokens(c["course_name"]))
        hits = sum(1 for q in qt if q in ct or (len(q) >= 4 and any(w.startswith(q) or q.startswith(w) and len(w) >= 4 for w in ct)))
        if hits and hits / len(qt) >= 0.5:
            scored.append((hits, c))
    if not scored:
        return []
    top = max(h for h, _ in scored)
    return [c for h, c in scored if h == top]


def remaining_text(info: dict) -> str:
    if info["allowed"] is None:
        return f"{info['used']} missed so far"
    left = info["allowed"] - info["used"]
    if left > 0:
        return f"{info['used']} of {info['allowed']} used, {left} left"
    if left == 0:
        return f"{info['used']} of {info['allowed']} used, NO leaves left"
    return f"{info['used']} of {info['allowed']} used, over the limit by {-left}"


def is_bare_intent(text: str) -> bool:
    """True for messages like 'missed', 'MISSED', 'I missed class', 'missed a class today' (no course named)."""
    rest = [t for t in _tokens(INTENT.sub(" ", text.lower())) if t not in STOP and t not in MONTHS
            and not t.isdigit() and not re.fullmatch(r"\d+(st|nd|rd|th)", t)]
    return not rest


_DAYWORD = re.compile(r"\b(yesterday|day before yesterday|today|\d{4}-\d{2}-\d{2}|"
                      r"(mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?|"
                      r"\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|"
                      r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}(?:st|nd|rd|th)?)\b", re.I)


def explicit_day(text: str, today: date) -> Optional[date]:
    """The date a message names ('last friday', '10 dec', '2026-12-09', 'yesterday'), or None if it names none."""
    return parse_day(text, today) if _DAYWORD.search(text) else None
