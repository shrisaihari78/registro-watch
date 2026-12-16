"""Evening check-in: which of today's classes did you miss? (pure helpers, no I/O)"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from . import config
from .models import ClassSession


def todays_classes(snapshot: Optional[List[ClassSession]], day_iso: str) -> List[Tuple[str, List[ClassSession]]]:
    """Classes held on `day_iso`, grouped per course in time order. Cancelled classes and events are excluded."""
    groups: dict = {}
    for s in sorted((x for x in (snapshot or []) if x.date == day_iso), key=lambda x: x.start or "00:00"):
        if s.kind == "event" or s.status == "cancelled":
            continue
        groups.setdefault(s.subject, []).append(s)
    return list(groups.items())


def due(snapshot: Optional[List[ClassSession]], last_checkin: str, now: datetime) -> bool:
    """Send once per day, at the configured time or 15 min after the last class ends, whichever is later."""
    day = now.date().isoformat()
    if last_checkin == day:
        return False
    groups = todays_classes(snapshot, day)
    if not groups:
        return False
    last_end = max((s.end for _, ss in groups for s in ss if s.end), default="")
    at = now.replace(hour=config.CHECKIN_HOUR, minute=config.CHECKIN_MINUTE, second=0, microsecond=0)
    if last_end:
        h, m = map(int, last_end.split(":"))
        at = max(at, now.replace(hour=h, minute=m, second=0, microsecond=0)
                 + timedelta(minutes=config.CHECKIN_AFTER_LAST_CLASS_MIN))
    return at <= now < now.replace(hour=23, minute=59) 
