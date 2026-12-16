"""Mirror a person's timetable into their own Google Sheet via their Apps Script web app URL (free, no keys)."""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import List

import httpx

from .models import ClassSession

log = logging.getLogger("sheets")
HEADER = ["Date", "Day", "Start", "End", "Course", "Faculty", "Room", "Session", "Credits", "Status"]


def _t(hhmm: str) -> str:
    if not hhmm:
        return ""
    h, m = map(int, hhmm.split(":"))
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def rows_for(sessions: List[ClassSession]) -> List[List[str]]:
    out = [HEADER]
    for s in sorted(sessions, key=lambda x: (x.date, x.start)):
        d = date.fromisoformat(s.date)
        out.append([s.date, d.strftime("%a"), _t(s.start), _t(s.end), s.subject, s.faculty, s.room,
                    s.session_no, s.extra.get("Credits", ""),
                    "Holiday/Event" if s.kind == "event" else s.status.capitalize()])
    return out


def push(url: str, sessions: List[ClassSession]) -> bool:
    try:
        r = httpx.post(url, json={"rows": rows_for(sessions), "updated": datetime.now().strftime("%d %b %Y %I:%M %p")},
                       timeout=30, follow_redirects=True)
        return r.status_code == 200 and r.text.strip() == "ok"
    except Exception as e:
        log.warning("sheet push failed: %s", type(e).__name__)
        return False
