"""Check one user's timetable against Registro, diff it, and notify."""
from __future__ import annotations

import logging
import sqlite3
from datetime import date, datetime
from zoneinfo import ZoneInfo

from . import sheets, config, deliver, format as fmt
from .diff import diff
from .registro import LoginFailed, NotPublished, RegistroClient, TwoFactorRequired
from .store import Store
from .telegram import Telegram

log = logging.getLogger("checker")
MAX_FAILS_BEFORE_ALERT = 3


def today():
    return datetime.now(ZoneInfo(config.TIMEZONE)).date()


def fetch_for(store: Store, row: sqlite3.Row):
    client = RegistroClient()
    try:
        client.login(row["email"], store.password(row))
        courses = client.fetch_courses()
        if courses:
            store.save_courses(row["chat_id"], courses)      # needed for leave tracking, even before publish
        return client.fetch_sessions(courses)
    finally:
        client.close()


def check_user(store: Store, tg: Telegram, row: sqlite3.Row) -> None:
    chat_id = row["chat_id"]
    try:
        sessions = fetch_for(store, row)
    except NotPublished:
        # Not an error. Tell the user once when it flips to published (handled below).
        store.save_check(chat_id, None, published=False)
        log.info("user %s: timetable not published yet", chat_id)
        return
    except TwoFactorRequired:
        tg.send(chat_id, "⚠️ Your Registro account asks for a 2FA/OTP code at login, so I can't check it automatically. "
                         "I've paused your alerts. If you turn off 2FA on Registro, send /register again.")
        store.set_active(chat_id, False)
        return
    except LoginFailed:
        n = store.record_failure(chat_id)
        if n >= MAX_FAILS_BEFORE_ALERT and not row["fail_notified"]:
            tg.send(chat_id, "⚠️ I can't log in to Registro with your saved credentials (password changed?). "
                             "Send /register to update them. I'm not checking your timetable until then.")
            store.mark_fail_notified(chat_id)
            store.set_active(chat_id, False)
        return
    except Exception as e:  # network blips, Registro down, parser problems
        n = store.record_failure(chat_id)
        log.warning("user %s: check failed (%s) [%d in a row]", chat_id, e, n)
        if n == 6 and not row["fail_notified"]:   # ~3 hours of failures
            tg.send(chat_id, f"⚠️ I couldn't reach/read Registro for a few hours ({escape_err(e)}). "
                             "Your alerts may be delayed. I'll keep trying.")
            store.mark_fail_notified(chat_id)
        return

    old = store.snapshot(row)
    was_published = bool(row["published"])
    store.save_check(chat_id, sessions, published=True)

    def sync_sheet():
        if row["sheet_url"] and not sheets.push(row["sheet_url"], sessions):
            tg.send(chat_id, "I couldn't update your Google Sheet. Check the script deployment; type <b>sheet</b> to set it up again.")

    if old is None or not was_published:
        sync_sheet()
        d = today()
        tg.send(chat_id, "Your timetable is now published and I'm tracking it. I'll alert you the moment anything changes. "
                         "You'll get each day's timetable every morning.")
        deliver.send_day(tg, chat_id, sessions, d, "Today:", store.leave_info(chat_id))
        return

    changes = diff(old, sessions, today().isoformat())
    if changes:
        sync_sheet()
        tg.send(chat_id, fmt.changes_message(changes))
        changed = [(c.new or c.old).date for c in changes]
        deliver.send_changed_days(tg, chat_id, sessions, today(), changed, store.leave_info(chat_id))
        log.info("user %s: %d change(s) sent", chat_id, len(changes))


def escape_err(e: Exception) -> str:
    return type(e).__name__


def send_digest(store: Store, tg: Telegram, row: sqlite3.Row) -> None:
    snap = store.snapshot(row)
    d = today()
    if snap is None:
        return
    deliver.send_day(tg, row["chat_id"], snap, d, "Good morning! Today's classes:", store.leave_info(row["chat_id"]))
    store.mark_digest(row["chat_id"], d.isoformat())
