from __future__ import annotations

from dataclasses import dataclass, field, asdict, fields
from typing import Dict


@dataclass(frozen=True)
class ClassSession:
    key: str          # stable identity of the session (Registro's session id if available)
    date: str         # YYYY-MM-DD
    start: str        # HH:MM (24h)
    end: str          # HH:MM (24h)
    subject: str
    room: str = ""
    faculty: str = ""
    status: str = "scheduled"   # "scheduled" | "cancelled"
    session_no: str = ""        # e.g. "23"
    session_type: str = ""      # e.g. "Presentations"
    course_code: str = ""       # e.g. "BBAT36V10"
    section: str = ""           # e.g. "S1"
    kind: str = "class"         # "class" | "exam" | "event" (holiday, workshop, registration...)
    extra: Dict[str, str] = field(default_factory=dict)   # anything else Registro adds: label -> value

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "ClassSession":
        names = {f.name for f in fields(ClassSession)}
        return ClassSession(**{k: v for k, v in d.items() if k in names})
