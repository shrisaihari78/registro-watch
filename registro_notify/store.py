"""SQLite storage. One row per user (Telegram chat <-> Registro login)."""
from __future__ import annotations

import json
import sqlite3
import time
from typing import List, Optional

from cryptography.fernet import Fernet

from . import config
from .models import ClassSession


def _fernet() -> Fernet:
    if not config.SECRET_KEY:
        raise RuntimeError("SECRET_KEY is not set. Run: python -m registro_notify keygen  and put it in .env")
    return Fernet(config.SECRET_KEY.encode())


SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
  chat_id      INTEGER PRIMARY KEY,
  email        TEXT NOT NULL,
  enc_password BLOB NOT NULL,
  active       INTEGER NOT NULL DEFAULT 1,
  snapshot     TEXT,                 -- JSON list of sessions from the last successful check
  published    INTEGER NOT NULL DEFAULT 0,
  last_checked REAL NOT NULL DEFAULT 0,
  last_digest  TEXT NOT NULL DEFAULT '',   -- YYYY-MM-DD of last morning digest
  fail_count   INTEGER NOT NULL DEFAULT 0,
  fail_notified INTEGER NOT NULL DEFAULT 0,
  created_at   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pending (       -- in-progress /register conversations
  chat_id INTEGER PRIMARY KEY,
  step    TEXT NOT NULL,
  email   TEXT
);
CREATE TABLE IF NOT EXISTS leave_rules (   -- allowed leaves per credit value, per person
  chat_id INTEGER NOT NULL,
  credits REAL    NOT NULL,
  allowed INTEGER NOT NULL,
  PRIMARY KEY (chat_id, credits)
);
CREATE TABLE IF NOT EXISTS leaves (        -- missed classes, per person
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id     INTEGER NOT NULL,
  course_name TEXT NOT NULL,
  course_code TEXT NOT NULL DEFAULT '',
  day         TEXT NOT NULL,             -- YYYY-MM-DD
  count       INTEGER NOT NULL DEFAULT 1,
  created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS leaves_by_chat ON leaves(chat_id);
"""

MIGRATIONS = [
    "ALTER TABLE users ADD COLUMN courses TEXT",     # JSON list of the person's enrolled courses
    "ALTER TABLE pending ADD COLUMN data TEXT",      # JSON scratch space for multi-step chats
    "ALTER TABLE users ADD COLUMN last_checkin TEXT NOT NULL DEFAULT ''",   # YYYY-MM-DD of last evening prompt
    "ALTER TABLE users ADD COLUMN sheet_url TEXT NOT NULL DEFAULT ''",     # person's Google Sheet web-app URL
    "ALTER TABLE leaves ADD COLUMN kind TEXT NOT NULL DEFAULT 'personal'",  # 'personal' | 'condonation'
]


class Store:
    def __init__(self, path=config.DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for m in MIGRATIONS:
            try:
                self.db.execute(m)
            except sqlite3.OperationalError:          # column already exists
                pass
        try:
            path.chmod(0o600)
        except OSError:
            pass

    # users
    def upsert_user(self, chat_id: int, email: str, password: str) -> None:
        enc = _fernet().encrypt(password.encode())
        self.db.execute(
            """INSERT INTO users(chat_id,email,enc_password,created_at) VALUES(?,?,?,?)
               ON CONFLICT(chat_id) DO UPDATE SET email=excluded.email, enc_password=excluded.enc_password,
               active=1, snapshot=NULL, published=0, last_checked=0, fail_count=0, fail_notified=0""",
            (chat_id, email, enc, time.time()),
        )

    def get_user(self, chat_id: int) -> Optional[sqlite3.Row]:
        return self.db.execute("SELECT * FROM users WHERE chat_id=?", (chat_id,)).fetchone()

    def get_kv(self, key: str, default: str = "") -> str:
        r = self.db.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return r["v"] if r else default

    def set_kv(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))

    def set_sheet(self, chat_id: int, url: str) -> None:
        self.db.execute("UPDATE users SET sheet_url=? WHERE chat_id=?", (url, chat_id))

    def active_users(self) -> List[sqlite3.Row]:
        return self.db.execute("SELECT * FROM users WHERE active=1").fetchall()

    def password(self, row: sqlite3.Row) -> str:
        return _fernet().decrypt(row["enc_password"]).decode()

    def delete_user(self, chat_id: int) -> None:
        for t in ("users", "pending", "leave_rules", "leaves"):
            self.db.execute(f"DELETE FROM {t} WHERE chat_id=?", (chat_id,))

    def set_active(self, chat_id: int, active: bool) -> None:
        self.db.execute("UPDATE users SET active=? WHERE chat_id=?", (1 if active else 0, chat_id))

    def snapshot(self, row: sqlite3.Row) -> Optional[List[ClassSession]]:
        if row["snapshot"] is None:
            return None
        return [ClassSession.from_dict(d) for d in json.loads(row["snapshot"])]

    def save_check(self, chat_id: int, sessions: Optional[List[ClassSession]], published: bool) -> None:
        snap = json.dumps([s.to_dict() for s in sessions]) if sessions is not None else None
        self.db.execute(
            "UPDATE users SET snapshot=COALESCE(?,snapshot), published=?, last_checked=?, fail_count=0, fail_notified=0 WHERE chat_id=?",
            (snap, 1 if published else 0, time.time(), chat_id),
        )

    def record_failure(self, chat_id: int) -> int:
        self.db.execute("UPDATE users SET fail_count=fail_count+1, last_checked=? WHERE chat_id=?", (time.time(), chat_id))
        return self.get_user(chat_id)["fail_count"]

    def mark_fail_notified(self, chat_id: int) -> None:
        self.db.execute("UPDATE users SET fail_notified=1 WHERE chat_id=?", (chat_id,))

    def mark_digest(self, chat_id: int, day: str) -> None:
        self.db.execute("UPDATE users SET last_digest=? WHERE chat_id=?", (day, chat_id))

    # pending registrations
    def set_pending(self, chat_id: int, step: str, email: Optional[str] = None, data: Optional[dict] = None) -> None:
        self.db.execute(
            "INSERT INTO pending(chat_id,step,email,data) VALUES(?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
            "step=excluded.step, email=excluded.email, data=excluded.data",
            (chat_id, step, email, json.dumps(data) if data is not None else None),
        )

    def pending_data(self, row) -> dict:
        return json.loads(row["data"]) if row is not None and row["data"] else {}

    def get_pending(self, chat_id: int) -> Optional[sqlite3.Row]:
        return self.db.execute("SELECT * FROM pending WHERE chat_id=?", (chat_id,)).fetchone()

    def clear_pending(self, chat_id: int) -> None:
        self.db.execute("DELETE FROM pending WHERE chat_id=?", (chat_id,))

    # ---- courses -----------------------------------------------------
    def save_courses(self, chat_id: int, courses: List[dict]) -> None:
        courses = [c for c in courses if not (c.get("dropped") or c.get("is_dropped") or c.get("active") is False
                                              or c.get("is_active") is False)]
        keep = [{"course_name": (c.get("course_name") or "").strip(), "code": c.get("code") or c.get("course_short_name") or "",
                 "credits": c.get("credits"), "faculty": c.get("professor_names") or ""} for c in courses]
        self.db.execute("UPDATE users SET courses=? WHERE chat_id=?", (json.dumps(keep), chat_id))

    def courses(self, chat_id: int) -> List[dict]:
        row = self.get_user(chat_id)
        return json.loads(row["courses"]) if row and row["courses"] else []

    # ---- leave rules (per person, per credit value) -------------------
    def set_rule(self, chat_id: int, credits: float, allowed: int) -> None:
        self.db.execute(
            "INSERT INTO leave_rules(chat_id,credits,allowed) VALUES(?,?,?) "
            "ON CONFLICT(chat_id,credits) DO UPDATE SET allowed=excluded.allowed", (chat_id, float(credits), int(allowed)))

    def rules(self, chat_id: int) -> dict:
        return {r["credits"]: r["allowed"] for r in
                self.db.execute("SELECT credits, allowed FROM leave_rules WHERE chat_id=?", (chat_id,))}

    def clear_rules(self, chat_id: int) -> None:
        self.db.execute("DELETE FROM leave_rules WHERE chat_id=?", (chat_id,))

    # ---- leaves ---------------------------------------------------------
    def add_leave(self, chat_id: int, course_name: str, code: str, day: str, count: int = 1,
                  kind: str = "personal") -> int:
        cur = self.db.execute(
            "INSERT INTO leaves(chat_id,course_name,course_code,day,count,created_at,kind) VALUES(?,?,?,?,?,?,?)",
            (chat_id, course_name, code, day, count, time.time(), kind))
        return cur.lastrowid

    def undo_last_leave(self, chat_id: int) -> Optional[sqlite3.Row]:
        row = self.db.execute("SELECT * FROM leaves WHERE chat_id=? ORDER BY id DESC LIMIT 1", (chat_id,)).fetchone()
        if row:
            self.db.execute("DELETE FROM leaves WHERE id=? AND chat_id=?", (row["id"], chat_id))
        return row

    def leaves_used(self, chat_id: int, kind: str = "personal") -> dict:
        """Missed sessions per course of one kind. Only 'personal' counts against the allowed leaves."""
        return {r["course_name"]: r["n"] for r in self.db.execute(
            "SELECT course_name, SUM(count) AS n FROM leaves WHERE chat_id=? AND kind=? GROUP BY course_name",
            (chat_id, kind))}

    def entries(self, chat_id: int, kind: str) -> List[sqlite3.Row]:
        """Every logged entry of one kind, oldest day first (for the /leave and /condonation lists)."""
        return self.db.execute("SELECT * FROM leaves WHERE chat_id=? AND kind=? ORDER BY day, id", (chat_id, kind)).fetchall()

    def reset_tracking(self, chat_id: int) -> None:
        """Fresh start: wipe logged leaves/condonations and check-in state (limits and login are kept)."""
        self.db.execute("DELETE FROM leaves WHERE chat_id=?", (chat_id,))
        self.db.execute("UPDATE users SET last_checkin='', last_digest='' WHERE chat_id=?", (chat_id,))

    def leave_info(self, chat_id: int) -> List[dict]:
        """One entry per enrolled course: used / allowed (allowed=None if the person has no rule for its credits)."""
        rules, used, condoned = self.rules(chat_id), self.leaves_used(chat_id), self.leaves_used(chat_id, "condonation")
        out = []
        for c in self.courses(chat_id):
            cr = c.get("credits")
            out.append({"course_name": c["course_name"], "code": c.get("code", ""), "credits": cr,
                        "allowed": rules.get(float(cr)) if cr is not None else None,
                        "used": int(used.get(c["course_name"], 0)),
                        "condoned": int(condoned.get(c["course_name"], 0))})
        return out

    # ---- per-day leave state (evening check-in toggles) ------------------
    def day_leave(self, chat_id: int, course_name: str, day: str) -> int:
        r = self.db.execute("SELECT COALESCE(SUM(count),0) AS n FROM leaves WHERE chat_id=? AND course_name=? AND day=?",
                            (chat_id, course_name, day)).fetchone()
        return int(r["n"])

    def day_state(self, chat_id: int, course_name: str, day: str) -> tuple:
        """(missed sessions, kind) for one course on one day; (0, '') if none."""
        r = self.db.execute("SELECT count, kind FROM leaves WHERE chat_id=? AND course_name=? AND day=? ORDER BY id DESC LIMIT 1",
                            (chat_id, course_name, day)).fetchone()
        return (int(r["count"]), r["kind"]) if r else (0, "")

    def set_day_leave(self, chat_id: int, course_name: str, code: str, day: str, count: int,
                      kind: str = "personal") -> None:
        """Make the missed sessions for (course, day) exactly `count` of `kind` (0 removes the entry)."""
        self.db.execute("DELETE FROM leaves WHERE chat_id=? AND course_name=? AND day=?", (chat_id, course_name, day))
        if count > 0:
            self.add_leave(chat_id, course_name, code, day, count, kind)

    def mark_checkin(self, chat_id: int, day: str) -> None:
        self.db.execute("UPDATE users SET last_checkin=? WHERE chat_id=?", (day, chat_id))
