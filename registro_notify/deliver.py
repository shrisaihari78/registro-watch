"""Send schedules to Telegram as table images, falling back to text if rendering/upload fails."""
from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import List, Optional

from . import format as fmt
from .models import ClassSession
from .render import render_day
from .telegram import Telegram

log = logging.getLogger("deliver")


def send_day(tg: Telegram, chat_id: int, sessions: List[ClassSession], d: date, caption: str = "",
             leave_info: Optional[List[dict]] = None) -> None:
    if not any(s.date == d.isoformat() for s in sessions):
        tg.send(chat_id, (f"{caption}\n\n" if caption else "") + fmt.day_schedule(sessions, d, '', leave_info))
        return
    try:
        tg.send_photo(chat_id, render_day(sessions, d, leave_info), caption)
    except Exception as e:
        log.warning("image send failed (%s); using text", e)
        tg.send(chat_id, (f"{caption}\n\n" if caption else "") + fmt.day_schedule(sessions, d, '', leave_info))


def _event_lines(sessions: List[ClassSession], start: date, days: int) -> List[str]:
    """Group the same holiday/event over consecutive days: 'Mon 21 – Thu 31 Dec: Christmas Break'."""
    end = start + timedelta(days=days - 1)
    evs = sorted((x for x in sessions if x.kind == "event" and start.isoformat() <= x.date <= end.isoformat()),
                 key=lambda x: (x.subject, x.date))
    out, cur = [], None
    for e in evs:
        d = date.fromisoformat(e.date)
        if cur and cur[0] == e.subject and d - cur[2] <= timedelta(days=1):
            cur[2] = d
        else:
            cur = [e.subject, d, d]
            out.append(cur)
    out.sort(key=lambda c: c[1])
    f = lambda d: d.strftime("%a %d %b")
    return [f"{f(a)}{'' if a == b else ' – ' + f(b)}: {name}" for name, a, b in out]


def send_week(tg: Telegram, chat_id: int, sessions: List[ClassSession], start: date, days: int = 7,
              leave_info: Optional[List[dict]] = None) -> None:
    sent = False
    for i in range(days):
        d = start + timedelta(days=i)
        if any(s.date == d.isoformat() and s.kind != "event" for s in sessions):
            send_day(tg, chat_id, sessions, d, "", leave_info)
            sent = True
    notes = _event_lines(sessions, start, days)
    if notes:
        tg.send(chat_id, "<b>Holidays and events</b>\n" + "\n".join(notes))
    elif not sent:
        tg.send(chat_id, "No classes in the next 7 days.")
    if not sent and notes:
        tg.send(chat_id, "No classes in this period.")


def send_timetable(tg: Telegram, chat_id: int, sessions: List[ClassSession], start: date,
                   changed_days: Optional[List[str]] = None, leave_info: Optional[List[dict]] = None,
                   window_days: int = 14, cap: int = 14) -> None:
    """A brand-new message set with the current timetable: every class day in the next `window_days`
    plus any changed day beyond that, then one line for holidays/events."""
    first = start.isoformat()
    days = {x.date for x in sessions if x.kind != "event"
            and first <= x.date <= (start + timedelta(days=window_days)).isoformat()}
    days |= {d for d in (changed_days or []) if d >= first}
    ordered = sorted(days)[:cap]
    tg.send(chat_id, "<b>Updated timetable</b>")
    for iso in ordered:
        send_day(tg, chat_id, sessions, date.fromisoformat(iso), "", leave_info)
    notes = _event_lines(sessions, start, window_days)
    if notes:
        tg.send(chat_id, "<b>Holidays and events</b>\n" + "\n".join(notes))
    if not ordered and not notes:
        tg.send(chat_id, "No classes scheduled in the coming days.")



def send_changed_days(tg: Telegram, chat_id: int, sessions: List[ClassSession], start: date,
                      changed_days: List[str], leave_info: Optional[List[dict]] = None, cap: int = 5) -> None:
    """After a change: a fresh timetable image for just the day(s) that changed, nothing else."""
    for iso in sorted({d for d in changed_days if d >= start.isoformat()})[:cap]:
        send_day(tg, chat_id, sessions, date.fromisoformat(iso), "Updated timetable:", leave_info)
