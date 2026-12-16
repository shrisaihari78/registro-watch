"""Registro API client + response parser.

VERIFIED (read from Registro's own front-end code + network traffic):
  POST {BASE}/api//api/authenticate  body {type:0, username, password, totp:"", rememberMe:true, version}
        -> {status, data:{data:{token, user, access_matrix}}}; auth header is `token: <raw jwt>` (no Bearer prefix; verified live)
  GET  {BASE}/api//stu-feedback/get-all-required-data-for-student/  -> data.terms[].id  (term ids)
  GET  {BASE}/api//api/student-term-sessions-for-timetable/<comma-joined term ids>/true -> my events
  Unpublished term => {"status": "Fail", "message": "Timetable not published ...", "data": null}

STILL UNVERIFIED (needs a published timetable): the exact field names inside each event
(search "TODO(verify)"). Events are calendar events: start/end are UTC and are converted to local time.
"""
from __future__ import annotations

import re
from typing import Any, List, Optional, Tuple

import httpx

from . import config
from .models import ClassSession


class LoginFailed(Exception):
    pass


class TwoFactorRequired(Exception):
    """Account needs a TOTP/OTP code at login; unattended checks are impossible."""


class NotPublished(Exception):
    pass


class RegistroError(Exception):
    pass


def _find_first(obj: Any, names: List[str]) -> Optional[Any]:
    """Depth-first search for the first key (case-insensitive) in `names`."""
    wanted = {n.lower() for n in names}
    stack = [obj]
    while stack:
        cur = stack.pop(0)
        if isinstance(cur, dict):
            for k, v in cur.items():
                if k.lower() in wanted and v not in (None, ""):
                    return v
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


class RegistroClient:
    def __init__(self, base_url: str = config.BASE_URL, timeout: float = 30.0):
        self.base = base_url.rstrip("/")
        self.http = httpx.Client(timeout=timeout, headers={"Accept": "application/json"})

    def close(self) -> None:
        self.http.close()

    # -- auth ---------------------------------------------------------
    def login(self, email: str, password: str) -> None:
        r = self.http.post(
            f"{self.base}/api//api/authenticate",
            json={"type": 0, "username": email, "password": password,
                  "totp": "", "rememberMe": True, "version": "v1.0.0"},
        )
        if r.status_code in (400, 401, 403):
            raise LoginFailed(f"HTTP {r.status_code}")
        r.raise_for_status()
        body = r.json()
        if str(body.get("status", "")).lower() == "fail":
            raise LoginFailed(str(body.get("message", "login failed")))
        data = (body.get("data") or {}).get("data") or {}
        token = data.get("token")
        if not token:
            # Front-end shows an OTP page when 2FA is on and no user id is returned.
            raise TwoFactorRequired("Registro asked for a 2FA/OTP code")
        self.http.headers["token"] = str(token)   # raw JWT, no "Bearer " prefix (verified live)

    # -- data ---------------------------------------------------------
    def term_ids(self) -> str:
        r = self.http.get(f"{self.base}/api//stu-feedback/get-all-required-data-for-student/")
        r.raise_for_status()
        body = r.json()
        if str(body.get("status", "")).lower() == "fail":
            raise RegistroError(str(body.get("message", "could not load terms")))
        terms = (body.get("data") or {}).get("terms") or []
        ids = [str(t["id"]) for t in terms if isinstance(t, dict) and t.get("id")]
        if not ids:
            raise NotPublished("No active terms for this student yet")
        return ",".join(ids)

    def fetch_raw_sessions(self) -> Any:
        r = self.http.get(
            f"{self.base}/api//api/student-term-sessions-for-timetable/{self.term_ids()}/true"
        )
        r.raise_for_status()
        body = r.json()
        if str(body.get("status", "")).lower() != "success":
            msg = str(body.get("message", ""))
            if "not published" in msg.lower():
                raise NotPublished(msg)
            raise RegistroError(msg or "unknown error from Registro")
        return body.get("data")

    def fetch_courses(self) -> List[dict]:
        """Enrolled courses (name, code, faculty, section, credits...). Best-effort: [] on any problem."""
        try:
            r = self.http.get(f"{self.base}/api//api/term-courses-for-student/{self.term_ids()}")
            r.raise_for_status()
            data = r.json().get("data") or []
            return [x for x in data if isinstance(x, dict)]
        except Exception:
            return []

    def fetch_sessions(self, courses: Optional[List[dict]] = None) -> List[ClassSession]:
        raw = self.fetch_raw_sessions()
        return parse_sessions(raw, courses if courses is not None else self.fetch_courses())


# -- parsing (UNVERIFIED field names; tolerant guesses) ------------------
_HHMM = re.compile(r"(\d{1,2}):(\d{2})")


def _hhmm(v: Any) -> str:
    m = _HHMM.search(str(v or ""))
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else ""


def _split_datetime(v: Any) -> Tuple[str, str]:
    """-> (YYYY-MM-DD, HH:MM) in local time. Registro sends UTC ISO strings (or epoch ms)."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    try:
        if isinstance(v, (int, float)):
            dt = datetime.fromtimestamp(v / 1000.0, tz=timezone.utc)
        else:
            s = str(v or "").strip().replace("Z", "+00:00")
            if "T" not in s and " " not in s:
                return (s[:10] if re.match(r"\d{4}-\d{2}-\d{2}", s) else "", "")
            dt = datetime.fromisoformat(s.replace(" ", "T", 1))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        loc = dt.astimezone(ZoneInfo(config.TIMEZONE))
        return loc.strftime("%Y-%m-%d"), loc.strftime("%H:%M")
    except Exception:
        d = re.search(r"\d{4}-\d{2}-\d{2}", str(v or ""))
        return (d.group(0) if d else "", _hhmm(v))


_TITLE = re.compile(r"^(?P<subject>.*?)\s*[-–]\s*(?P<no>\d+)\s*(?:\((?P<type>[^)]*)\))?\s*$")
_IDLIKE = re.compile(r"^[0-9a-f-]{16,}$", re.I)
_SKIP = {"id", "title", "start", "end", "color", "textcolor", "allday", "draggable", "resizable", "cssclass",
         "actions", "primary", "secondary", "status", "session_status"}


def parse_title(title: str):
    """'Intro to Python - 35 (Presentations)' -> ('Intro to Python', '35', 'Presentations')."""
    m = _TITLE.match(title.strip())
    if not m:
        return title.strip(), "", ""
    return m.group("subject").strip(), m.group("no"), (m.group("type") or "").strip()


def _label(key: str) -> str:
    k = re.sub(r"([a-z])([A-Z])", r"\1 \2", key).replace("_", " ").strip()
    return k[:1].upper() + k[1:]


def _norm(x: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", x.lower()).strip()


def _course_for(subject: str, courses: List[dict]) -> Optional[dict]:
    n = _norm(subject)
    for c in courses:
        if _norm(str(c.get("course_name", ""))) == n:
            return c
    for c in courses:
        cn = _norm(str(c.get("course_name", "")))
        if cn and (cn in n or n in cn):
            return c
    return None


def _pick(rec: dict, *names: str) -> Any:
    """First non-empty top-level value among `names` (ordered); falls back to a deep search."""
    for n in names:
        v = rec.get(n)
        if v not in (None, ""):
            return v
    return _find_first(rec, list(names))


_CODE_IN_TITLE = re.compile(r":\s*([A-Za-z0-9]{5,})\s*-")        # "Sem 6 : BBAT36V10 - RMK(S1)-4"


def parse_sessions(data: Any, courses: Optional[List[dict]] = None) -> List[ClassSession]:
    """Parse Registro's timetable feed.

    VERIFIED real fields: start, end (UTC), title, course, section, professor, session_number,
    classroom_name, color, is_holiday, is_exam.  Holidays/workshops/registration come in the same feed
    with is_holiday=true and no course; they become kind="event".  Entries have no id, so a class is
    identified by (course, section, session_number) and a time/room move reads as an *update*.
    """
    courses = courses or []
    records: List[dict] = []
    if isinstance(data, list):
        records = [x for x in data if isinstance(x, dict)]
    elif isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                records.extend(x for x in v if isinstance(x, dict))

    out: List[ClassSession] = []
    events: dict = {}
    for rec in records:
        d1, t1 = _split_datetime(_pick(rec, "start", "start_time", "startTime"))
        d2, t2 = _split_datetime(_pick(rec, "end", "end_time", "endTime"))
        d0, _ = _split_datetime(_pick(rec, "date", "session_date", "sessionDate"))
        date_ = d0 or d1
        title = str(rec.get("title") or "").strip()
        if not date_:
            continue

        if rec.get("is_holiday") is True:
            # holiday / workshop / registration: shown as a note. The feed repeats these once per batch (sometimes
            # with different times), so collapse them; if any copy is all-day, the note is all-day.
            if not title:
                continue
            allday = (t1 <= "08:30" and t2 >= "23:00") or d1 != d2 or not t1
            ident = (date_, title.lower())
            if ident in events:
                prev = events[ident]
                prev["allday"] = prev["allday"] or allday
                if not prev["allday"] and t1 and (t1 < prev["t1"]):
                    prev["t1"], prev["t2"] = t1, t2
                continue
            events[ident] = {"title": title, "date": date_, "t1": t1, "t2": t2, "allday": allday}
            continue

        named = _pick(rec, "course", "course_name", "courseName", "subject")
        subject, no, stype = (str(named).strip(), "", "") if named else parse_title(title)
        no = str(_pick(rec, "session_number", "session_no", "sessionNo") or no)
        faculty = str(_pick(rec, "professor", "faculty", "faculty_name", "professor_names", "teacher") or "").strip()
        room = str(_pick(rec, "classroom_name", "room", "room_name", "venue") or "").strip()
        section = str(_pick(rec, "section", "section_label") or "").strip()
        m = _CODE_IN_TITLE.search(title)
        code = (m.group(1) if m else "") or str(_pick(rec, "course_code", "code") or "")
        raw_status = str(_pick(rec, "status", "session_status") or "").lower()
        status = "cancelled" if ("cancel" in raw_status or "cancel" in title.lower()) else "scheduled"
        if not subject:
            continue

        extra: dict = {}
        c = _course_for(subject, courses)
        if c:
            faculty = faculty or str(c.get("professor_names") or "").strip()
            code = code or str(c.get("code") or c.get("course_short_name") or "")
            section = section or str(c.get("section_label") or "")
            if c.get("credits") is not None:
                extra["Credits"] = f"{c['credits']:g}" if isinstance(c["credits"], (int, float)) else str(c["credits"])
            if c.get("course_type"):
                extra["Type"] = str(c["course_type"])
            if c.get("num_of_sessions"):
                extra["Total sessions"] = str(c["num_of_sessions"])

        # identity survives date/time/room changes: course + section + session number
        key = str(rec.get("id") or (f"{code or _norm(subject)}|{section}|{no}" if no else f"{date_}|{t1}|{_norm(subject)}"))
        out.append(ClassSession(key=key, date=date_, start=t1, end=t2, subject=subject, room=room, faculty=faculty,
                                status=status, session_no=no, session_type=stype, course_code=code, section=section,
                                kind="exam" if rec.get("is_exam") is True else "class", extra=extra))
    for (date_, tl), e in events.items():
        out.append(ClassSession(key=f"event|{date_}|{_norm(e['title'])}", date=date_,
                                start="" if e["allday"] else e["t1"], end="" if e["allday"] else e["t2"],
                                subject=e["title"].title() if e["title"].isupper() else e["title"], kind="event"))
    out.sort(key=lambda x: (x.date, x.start or "00:00", x.subject))
    return out
