"""Compare two timetable snapshots and describe what changed."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List

from .models import ClassSession

TRACKED = ("date", "start", "end", "subject", "room", "faculty", "status")


@dataclass
class Change:
    kind: str                       # added | removed | changed
    new: ClassSession | None = None
    old: ClassSession | None = None
    fields: List[str] | None = None


def diff(old: List[ClassSession], new: List[ClassSession], from_date: str) -> List[Change]:
    """Only sessions on/after `from_date` are compared, so past classes dropping off aren't noise."""
    o: Dict[str, ClassSession] = {s.key: s for s in old if s.date >= from_date}
    n: Dict[str, ClassSession] = {s.key: s for s in new if s.date >= from_date}
    changes: List[Change] = []
    for k, s in n.items():
        if k not in o:
            changes.append(Change("added", new=s))
        else:
            fields = [f for f in TRACKED if getattr(o[k], f) != getattr(s, f)]
            if fields:
                changes.append(Change("changed", new=s, old=o[k], fields=fields))
    for k, s in o.items():
        if k not in n:
            changes.append(Change("removed", old=s))
    changes.sort(key=lambda c: ((c.new or c.old).date, (c.new or c.old).start))
    return changes
