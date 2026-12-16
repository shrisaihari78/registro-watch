"""Turn schedules and changes into Telegram messages (HTML parse mode).

One class looks like:

    8:45 AM – 10:00 AM
    **Legal Aspects of Business**

    Prof. Ramya Kamath H

    Credits: 3
    Leave taken: –
"""
from __future__ import annotations

from datetime import date, timedelta
from html import escape
from typing import List

from .diff import Change
from .models import ClassSession

DIVIDER = "────────────────────"
LEAVE_PLACEHOLDER = "–"     # TODO: "leave taken" feature, to be built later


def _fmt12(hhmm: str) -> str:
    if not hhmm:
        return "?"
    h, m = map(int, hhmm.split(":"))
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def leave_text(s: ClassSession, leave_info) -> str:
    from .registro import _course_for
    c = _course_for(s.subject, leave_info or [])
    if not c:
        return LEAVE_PLACEHOLDER
    return f"{c['used']} / {c['allowed']}" if c["allowed"] is not None else f"{c['used']}"


def _time(s: ClassSession) -> str:
    return f"{_fmt12(s.start)} – {_fmt12(s.end)}" if s.start else "Time not listed"


def class_text(s: ClassSession, leave_info=None) -> str:
    if s.kind == "event":
        when = _time(s) if s.start else "All day"
        return f"{when}\n<b>{escape(s.subject)}</b>\n(not a class)"
    credits = s.extra.get("Credits") or "–"
    if s.status == "cancelled":
        title = f"<b><s>{escape(s.subject)}</s></b> (CANCELLED)"
    else:
        title = f"<b>{escape(s.subject)}</b>"
    return "\n".join([
        _time(s),
        title,
        "",
        escape(s.faculty) if s.faculty else "Faculty not listed",
        "",
        f"Credits: {escape(credits)}",
        f"Leave taken: {leave_text(s, leave_info)}",
    ])


def day_title(d: str, n: int | None = None) -> str:
    dt = date.fromisoformat(d)
    extra = f" · {n} {'class' if n == 1 else 'classes'}" if n is not None else ""
    return f"<b>{dt.strftime('%A, %d %b %Y')}</b>{extra}"


def day_block(d: str, sessions: List[ClassSession], leave_info=None) -> str:
    todays = sorted((s for s in sessions if s.date == d), key=lambda s: s.start)
    body = f"\n{DIVIDER}\n".join(class_text(s, leave_info) for s in todays)
    return f"{day_title(d, sum(1 for x in todays if x.kind != 'event'))}\n{DIVIDER}\n{body}"


def day_schedule(sessions: List[ClassSession], d: date, heading: str = "", leave_info=None) -> str:
    iso = d.isoformat()
    if not any(s.date == iso for s in sessions):
        return f"{day_title(iso)}\n{DIVIDER}\nNo classes"
    return day_block(iso, sessions, leave_info)


def week_schedule(sessions: List[ClassSession], start: date, days: int = 7) -> str:
    parts = []
    for i in range(days):
        iso = (start + timedelta(days=i)).isoformat()
        if any(s.date == iso for s in sessions):
            parts.append(day_block(iso, sessions))
    return f"\n\n{'━' * 20}\n\n".join(parts) if parts else "No classes in the next 7 days."


# ---------------------------------------------------------------- change alerts
def _diff_lines(o: ClassSession, n: ClassSession, fields: List[str]) -> List[str]:
    out = []
    if "status" in fields:
        out.append("<b>Cancelled</b>" if n.status == "cancelled" else "<b>Back on</b>")
    if "start" in fields or "end" in fields:
        out.append(f"Time: {_fmt12(o.start)} – {_fmt12(o.end)} → <b>{_fmt12(n.start)} – {_fmt12(n.end)}</b>")
    if "date" in fields:
        f = lambda x: date.fromisoformat(x).strftime("%a %d %b")
        out.append(f"Date: {f(o.date)} → <b>{f(n.date)}</b>")
    if "room" in fields:
        out.append(f"Room: {escape(o.room or '–')} → <b>{escape(n.room or '–')}</b>")
    if "faculty" in fields:
        out.append(f"Faculty: {escape(o.faculty or '–')} → <b>{escape(n.faculty or '–')}</b>")
    if "subject" in fields:
        out.append(f"Course: {escape(o.subject)} → <b>{escape(n.subject)}</b>")
    return out


def changes_message(changes: List[Change]) -> str:
    out = ["<b>TIMETABLE CHANGED</b>"]
    for c in changes:
        s = c.new or c.old
        head = day_title(s.date)
        if c.kind == "added":
            out.append(f"{head}\n<b>{'New note' if c.new.kind == 'event' else 'New class'}</b>\n{DIVIDER}\n{class_text(c.new)}")
        elif c.kind == "removed":
            out.append(f"{head}\n<b>Removed</b>\n{DIVIDER}\n{class_text(c.old)}")
        else:
            out.append(f"{head}\n<b>Updated</b>\n{DIVIDER}\n{class_text(c.new)}\n\n"
                       + "\n".join(_diff_lines(c.old, c.new, c.fields or [])))
    return "\n\n".join(out)
