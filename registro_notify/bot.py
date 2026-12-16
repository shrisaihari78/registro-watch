"""Telegram bot logic.

Slash commands (kept deliberately tiny):
    /leave        list of personal leaves taken, with dates
    /condonation  list of condonations, with dates
Everything else is plain words: 'missed' (log a class), 'today', 'tomorrow', 'week', 'undo',
'limits', 'forget me', 'cancel'. Telegram's own /start is also accepted.
"""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from html import escape
from typing import Any, Dict, List, Optional

from . import checkin as ci, config, deliver, leaves as lv
from .checker import check_user, today
from .registro import LoginFailed, RegistroClient, TwoFactorRequired, _course_for
from . import nlu
from .store import Store
from .telegram import Telegram

log = logging.getLogger("bot")

MENU = [("leave", "Leaves taken, with dates"), ("condonation", "Condonations, with dates")]

HELP = (
    "<b>TAPMI timetable bot</b>\n"
    "Type <b>missed</b> to log a class you missed. You'll pick the class, then <i>personal leave</i> or <i>condonation</i>.\n"
    "/leave – leaves you've taken\n"
    "/condonation – your condonations\n"
    "Type <b>edit</b> to change attendance for an earlier day"
)

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
KINDS = {"p": "personal", "c": "condonation"}
KIND_LABEL = {"personal": "personal leave", "condonation": "condonation"}


def _fmt_day(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%a %d %b")


class Bot:
    def __init__(self, store: Store, tg: Telegram):
        self.store, self.tg = store, tg

    # =================================================================
    # Routing
    # =================================================================
    def handle(self, update: Dict[str, Any]) -> None:
        if "callback_query" in update:
            self.handle_callback(update["callback_query"])
            return
        msg = update.get("message")
        if not msg or "text" not in msg:
            return
        chat = msg["chat"]
        if chat.get("type") != "private":      # never handle credentials in groups
            return
        chat_id, text, mid = chat["id"], msg["text"].strip(), msg["message_id"]
        try:
            pending = self.store.get_pending(chat_id)
            word = re.sub(r"\s+", " ", text.lower()).strip(" .!")
            if text.startswith("/"):
                self.command(chat_id, text.split()[0].split("@")[0].lower())
            elif word == "cancel":
                self.store.clear_pending(chat_id)
                self.tg.send(chat_id, "Cancelled.")
            elif pending and pending["step"] == "sheet":
                self.sheet_step(chat_id, text)
            elif pending and pending["step"] == "rules":
                self.rules_text(chat_id, text)
            elif pending:
                self.register_step(chat_id, pending, text, mid)
            elif EMAIL_RE.match(text):
                self.begin_login(chat_id, text)
            elif self.store.get_user(chat_id):
                self.user_text(chat_id, text, word)
            else:
                self.tg.send(chat_id, "Hi! Send me your <b>Registro email</b> to get started.")
        except Exception:
            log.exception("handler error")
            self.tg.send(chat_id, "Something went wrong on my side. Please try again.")

    def command(self, chat_id: int, cmd: str) -> None:
        user = self.store.get_user(chat_id)
        if cmd == "/start":
            self.tg.send(chat_id, HELP if user else
                         "Hi! I'll track your Registro timetable and message you the moment anything changes.\n\n"
                         "Send me your <b>Registro email</b> to begin.")
        elif not user:
            self.tg.send(chat_id, "Send me your <b>Registro email</b> first.")
        elif cmd == "/leave":
            self.send_list(chat_id, "personal")
        elif cmd == "/condonation":
            self.send_list(chat_id, "condonation")
        else:
            self.tg.send(chat_id, HELP)

    def _dispatch(self, chat_id: int, r: dict) -> None:
        from . import nlu
        cmd = r["command"]
        if cmd == "none":
            self.tg.send(chat_id, escape(r["reply"], quote=False) if r["reply"] else HELP)
        elif cmd == "leaves":
            self.send_list(chat_id, "personal")
        elif cmd == "condonations":
            self.send_list(chat_id, "condonation")
        elif cmd in nlu.SIMPLE or lv.has_leave_intent(cmd):
            self.user_text(chat_id, cmd, cmd.lower())
        else:
            self.tg.send(chat_id, HELP)

    def _rule_command(self, chat_id: int, text: str) -> bool:
        from . import nlu
        r = nlu.rules(text)
        if r is None:
            return False
        self._dispatch(chat_id, r)
        return True

    def converse(self, chat_id: int, text: str) -> None:
        """Whatever the fixed rules didn't catch: the optional language model, else the short help."""
        from . import nlu
        names = [c["course_name"] for c in self.store.courses(chat_id)]
        r = nlu.interpret(text, names, today())
        if r is None:
            self.tg.send(chat_id, HELP)
        else:
            self._dispatch(chat_id, r)

    def start_sheet(self, chat_id: int) -> None:
        self.store.set_pending(chat_id, "sheet")
        self.tg.send(chat_id,
            "<b>Google Sheet sync</b> (your own sheet; nobody else sees it)\n"
            "1. Create a Google Sheet.\n"
            "2. Extensions > Apps Script, paste the contents of <code>deploy/google-sheet.gs</code> from the bot folder.\n"
            "3. Deploy > New deployment > Web app. Execute as <b>Me</b>, access <b>Anyone</b>. Authorize.\n"
            "4. Send me the Web app URL (starts with https://script.google.com/...).\n"
            "Send <b>off</b> to stop syncing, or <b>cancel</b>.")

    def sheet_step(self, chat_id: int, text: str) -> None:
        from . import sheets
        s = self.store
        if text.strip().lower() == "off":
            s.set_sheet(chat_id, ""); s.clear_pending(chat_id)
            self.tg.send(chat_id, "Sheet sync turned off.")
            return
        if not text.startswith("https://script.google.com/"):
            self.tg.send(chat_id, "That doesn't look like the Web app URL (https://script.google.com/...). Try again, or send <b>cancel</b>.")
            return
        snap = s.snapshot(s.get_user(chat_id)) or []
        if not sheets.push(text, snap):
            self.tg.send(chat_id, "I couldn't write to that URL. Make sure access is set to <b>Anyone</b> and send the URL again.")
            return
        s.set_sheet(chat_id, text); s.clear_pending(chat_id)
        self.tg.send(chat_id, "Connected. Your timetable is in the <b>Timetable</b> tab and will update automatically whenever Registro changes.")

    def user_text(self, chat_id: int, text: str, word: str) -> None:
        s, tg = self.store, self.tg
        snap = s.snapshot(s.get_user(chat_id))
        if word in ("today", "tomorrow", "week"):
            if snap is None:
                tg.send(chat_id, "Your timetable hasn't been published on Registro yet. I'll message you as soon as it is.")
                return
            d, li = today(), s.leave_info(chat_id)
            if word == "week":
                deliver.send_week(tg, chat_id, snap, d, 7, li)
            else:
                deliver.send_day(tg, chat_id, snap, d + timedelta(days=1 if word == "tomorrow" else 0), "", li)
        elif word == "undo":
            r = s.undo_last_leave(chat_id)
            tg.send(chat_id, "Nothing to undo." if not r else
                    f"Removed: {escape(r['course_name'])} ({KIND_LABEL.get(r['kind'], r['kind'])}, {_fmt_day(r['day'])}).")
        elif word in ("limits", "my limits", "change limits"):
            self.start_rules(chat_id, restart=True)
        elif word in ("forget me", "delete me", "delete my data"):
            s.delete_user(chat_id)
            tg.send(chat_id, "Deleted your stored login and all your data.")
        elif nlu.is_edit(text):
            self.start_edit(chat_id, text)
        elif self._rule_command(chat_id, text):
            pass
        elif lv.has_leave_intent(text):
            self.leave_from_text(chat_id, text)
        elif word in ("sheet", "google sheet", "sheets"):
            self.start_sheet(chat_id)
        elif word == "checkin":
            self.send_checkin(chat_id, today(), manual=True)
        else:
            self.converse(chat_id, text)

    # =================================================================
    # Registration
    # =================================================================
    def begin_login(self, chat_id: int, email: str) -> None:
        self.store.set_pending(chat_id, "password", email.strip())
        self.tg.send(chat_id, "Got it. Now send your <b>Registro password</b>. I'll delete your message "
                              "right away and keep it encrypted. (Type cancel to stop.)")

    def register_step(self, chat_id: int, pending, text: str, mid: int) -> None:
        s, tg = self.store, self.tg
        if pending["step"] != "password":          # legacy/unknown state: restart cleanly
            s.clear_pending(chat_id)
            tg.send(chat_id, "Send me your <b>Registro email</b>.")
            return
        tg.delete(chat_id, mid)                      # remove the password from the chat
        email = pending["email"]
        s.clear_pending(chat_id)
        tg.send(chat_id, "Verifying your login…")
        client = RegistroClient()
        try:
            client.login(email, text)
        except TwoFactorRequired:
            tg.send(chat_id, "Your Registro account requires a 2FA/OTP code at login, which I can't enter automatically. "
                             "Unattended alerts won't work unless 2FA is off for your account.")
            return
        except LoginFailed as e:
            tg.send(chat_id, f"Registro rejected the login: <i>{escape(str(e))}</i>\nSend your email again to retry.")
            return
        except Exception as e:
            tg.send(chat_id, f"Couldn't reach Registro ({type(e).__name__}). Send your email again to retry later.")
            return
        finally:
            client.close()
        s.upsert_user(chat_id, email, text)
        tg.send(chat_id, f"Linked! I'll check Registro every {config.CHECK_INTERVAL_MIN} minutes and send you a new "
                         "message with the updated timetable whenever anything changes. Fetching your timetable now…")
        check_user(s, tg, s.get_user(chat_id))
        if not s.get_user(chat_id)["published"]:
            tg.send(chat_id, "Your timetable isn't published on Registro yet; I'll tell you the moment it is.")
        self.start_rules(chat_id, restart=True)

    # =================================================================
    # Leave limits: asked to every person, per credit value
    # =================================================================
    SUGGEST = {3.0: (3, 5), 2.0: (2, 4)}

    def start_rules(self, chat_id: int, restart: bool = False) -> None:
        s, tg = self.store, self.tg
        courses = s.courses(chat_id)
        credits = sorted({float(c["credits"]) for c in courses if c.get("credits") is not None}, reverse=True)
        if not credits:
            tg.send(chat_id, "I couldn't load your course list yet, so I can't set up leave limits. "
                             "Type limits once your courses show up on Registro.")
            return
        if restart:
            s.clear_rules(chat_id)
        s.set_pending(chat_id, "rules", None, {"queue": credits})
        tg.send(chat_id, "<b>Leave limits</b>\nLeave rules can differ between people, so tell me yours. "
                         "I'll track your personal leaves against them.")
        self.ask_next_rule(chat_id)

    def ask_next_rule(self, chat_id: int) -> None:
        s, tg = self.store, self.tg
        pend = s.get_pending(chat_id)
        queue = s.pending_data(pend).get("queue", [])
        if not queue:
            s.clear_pending(chat_id)
            self.send_limits(chat_id, "All set. Your leave limits:")
            return
        cr = queue[0]
        names = [c["course_name"] for c in s.courses(chat_id) if c.get("credits") is not None and float(c["credits"]) == cr]
        opts = self.SUGGEST.get(cr)
        buttons = [[(f"{n} leaves", f"R|{cr:g}|{n}") for n in opts]] if opts else []
        buttons.append([("Not sure yet", f"R|{cr:g}|-1")])
        hint = (f"Usually {opts[0]} or {opts[1]}. Tap one, or type a number." if opts else "Type the number of leaves allowed.") \
               + " Not sure? Tap 'Not sure yet'; type limits any time to change it."
        tg.send(chat_id, f"How many leaves are allowed for your <b>{cr:g}-credit</b> courses?\n"
                         + "\n".join(f"• {escape(n)}" for n in names) + f"\n\n{hint}", buttons)

    def answer_rule(self, chat_id: int, n: int) -> None:
        s = self.store
        pend = s.get_pending(chat_id)
        queue = s.pending_data(pend).get("queue", [])
        if not pend or pend["step"] != "rules" or not queue:
            return
        if n >= 0:                                   # -1 = "not sure yet"
            s.set_rule(chat_id, queue[0], n)
        s.set_pending(chat_id, "rules", None, {"queue": queue[1:]})
        self.ask_next_rule(chat_id)

    def rules_text(self, chat_id: int, text: str) -> None:
        if re.fullmatch(r"\d{1,2}", text.strip()):
            self.answer_rule(chat_id, int(text.strip()))
        elif re.search(r"\b(not sure|unsure|later|skip|don'?t know|idk|dunno)\b", text, re.I):
            self.answer_rule(chat_id, -1)
        else:
            self.tg.send(chat_id, "Please reply with a number (e.g. 3), or tap a button. Type cancel to skip.")

    def send_limits(self, chat_id: int, header: str) -> None:
        info = self.store.leave_info(chat_id)
        lines = [f"<b>{header}</b>", ""]
        for i in sorted(info, key=lambda x: x["course_name"]):
            lim = f"{i['allowed']} allowed" if i["allowed"] is not None else "limit not set"
            lines.append(f"{escape(i['course_name'])}: {lim}")
        self.tg.send(chat_id, "\n".join(lines))

    # =================================================================
    # The two lists: /leave and /condonation
    # =================================================================
    def send_list(self, chat_id: int, kind: str) -> None:
        s = self.store
        rows = s.entries(chat_id, kind)
        title = "Leaves taken" if kind == "personal" else "Condonations"
        if not rows:
            self.tg.send(chat_id, f"<b>{title}</b>\nNone yet. Type <b>missed</b> to log a class.")
            return
        total = sum(r["count"] for r in rows)
        lines = [f"<b>{title}</b> · {total} total", ""]
        for r in rows:
            times = f"  (x{r['count']})" if r["count"] > 1 else ""
            lines.append(f"{_fmt_day(r['day'])} · {escape(r['course_name'])}{times}")
        if kind == "personal":
            lines += ["", "<b>Used / allowed</b>"]
            for i in sorted(s.leave_info(chat_id), key=lambda x: x["course_name"]):
                if i["used"]:
                    lim = f"{i['used']} / {i['allowed']}" if i["allowed"] is not None else f"{i['used']}"
                    lines.append(f"{escape(i['course_name'])}: {lim}")
        else:
            lines += ["", "Condonations don't count against your allowed leaves."]
        self.tg.send(chat_id, "\n".join(lines))

    # =================================================================
    # Logging a missed class: pick the class, then pick personal leave / condonation
    # =================================================================
    def _blocked_before_start(self, chat_id: int, day: date) -> bool:
        if day < config.TRACKING_START:
            self.tg.send(chat_id, f"Tracking starts on {config.TRACKING_START.strftime('%A, %d %b %Y')}, "
                                  f"so I can't log {_fmt_day(day.isoformat())}.")
            return True
        return False

    def leave_from_text(self, chat_id: int, text: str) -> None:
        s, tg = self.store, self.tg
        courses = s.courses(chat_id)
        if not courses:
            tg.send(chat_id, "I don't have your course list yet. Try again in a few minutes.")
            return
        matches = lv.match_courses(text, courses)
        count, day = lv.parse_count(text), lv.parse_day(text, today())
        if self._blocked_before_start(chat_id, day):
            return
        if not matches:
            if not lv.is_bare_intent(text):
                tg.send(chat_id, "I couldn't tell which course you missed. Tap one:")
            self.pick_course(chat_id, count, day)
        elif len(matches) > 1:
            tg.send(chat_id, "Which one did you mean?", self._course_buttons(courses, matches, count, day, chat_id))
        else:
            self.ask_kind(chat_id, courses.index(matches[0]), count, day)

    def _course_buttons(self, courses, subset, count: int, day: date, chat_id: int):
        idx = {c["course_name"]: i for i, c in enumerate(courses)}
        info = {i["course_name"]: i for i in self.store.leave_info(chat_id)}

        def label(c):
            i = info.get(c["course_name"])
            tag = "" if not i else (f"  ({i['used']}/{i['allowed']})" if i["allowed"] is not None else f"  ({i['used']})")
            name = c["course_name"]
            return (name if len(name) <= 36 else name[:35].rstrip() + "…") + tag
        return [[(label(c), f"L|{idx[c['course_name']]}|{count}|{day.isoformat()}")] for c in subset]

    def pick_course(self, chat_id: int, count: int = 1, day: Optional[date] = None) -> None:
        courses = self.store.courses(chat_id)
        if not courses:
            self.tg.send(chat_id, "I don't have your course list yet.")
            return
        day = day or today()
        if self._blocked_before_start(chat_id, day):
            return
        self.tg.send(chat_id, f"Which class did you miss ({_fmt_day(day.isoformat())})? "
                              "The number is personal leaves used so far.",
                     self._course_buttons(courses, courses, count, day, chat_id))

    def ask_kind(self, chat_id: int, idx: int, count: int, day: date) -> None:
        course = self.store.courses(chat_id)[idx]
        base = f"{idx}|{count}|{day.isoformat()}"
        self.tg.send(chat_id, f"<b>{escape(course['course_name'])}</b> · {_fmt_day(day.isoformat())}\nHow should I mark it?",
                     [[("Mark as personal leave", f"LT|{base}|p")], [("Condonation", f"LT|{base}|c")]])

    def log_leave(self, chat_id: int, course: dict, count: int, day: date, kind: str) -> None:
        s, tg = self.store, self.tg
        if self._blocked_before_start(chat_id, day):
            return
        s.add_leave(chat_id, course["course_name"], course.get("code", ""), day.isoformat(), count, kind)
        info = next(i for i in s.leave_info(chat_id) if i["course_name"] == course["course_name"])
        n = f"{count} class" + ("es" if count != 1 else "")
        head = f"Logged as <b>{KIND_LABEL[kind]}</b>: <b>{escape(course['course_name'])}</b>, {n} on {_fmt_day(day.isoformat())}."
        if kind == "condonation":
            msg = f"{head}\nCondonations for this course: {info['condoned']}. It doesn't count against your leaves."
        else:
            msg = f"{head}\n{lv.remaining_text(info)}."
            if info["allowed"] is not None:
                left = info["allowed"] - info["used"]
                msg += ("\nYou are over the allowed limit for this course." if left < 0 else
                        "\nThis was your last allowed leave. Don't miss any more." if left == 0 else
                        "\nOnly 1 leave left for this course." if left == 1 else "")
        tg.send(chat_id, msg + "\n(Type undo to remove.)")
        if kind == "personal" and not s.rules(chat_id):
            tg.send(chat_id, "I don't have your leave limits yet, so I can't count what's left.")
            self.start_rules(chat_id)

    # =================================================================
    # Callbacks (buttons)
    # =================================================================
    def handle_callback(self, cb: Dict[str, Any]) -> None:
        msg = cb.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") != "private" or cb.get("from", {}).get("id") != chat.get("id"):
            return
        chat_id, data, mid = chat["id"], cb.get("data", ""), msg.get("message_id")
        s = self.store
        toast = ""
        try:
            p = data.split("|")
            if p[0] == "R" and len(p) == 3:
                pend = s.get_pending(chat_id)
                if pend and pend["step"] == "rules":
                    self.tg.clear_buttons(chat_id, mid)
                    self.answer_rule(chat_id, int(p[2]))
            elif not s.get_user(chat_id):
                return
            elif p[0] == "L" and len(p) == 4:                       # picked a course -> ask personal / condonation
                courses = s.courses(chat_id)                         # indexes refer to THIS person's courses only
                if 0 <= int(p[1]) < len(courses):
                    self.tg.clear_buttons(chat_id, mid)
                    self.ask_kind(chat_id, int(p[1]), int(p[2]), date.fromisoformat(p[3]))
            elif p[0] == "LT" and len(p) == 5 and p[4] in KINDS:      # picked the kind -> log it
                courses = s.courses(chat_id)
                if 0 <= int(p[1]) < len(courses):
                    self.tg.clear_buttons(chat_id, mid)
                    self.log_leave(chat_id, courses[int(p[1])], int(p[2]), date.fromisoformat(p[3]), KINDS[p[4]])
            elif p[0] == "C" and len(p) == 3:                        # check-in: open the choice for one class
                self.checkin_choose(chat_id, mid, int(p[1]), p[2])
            elif p[0] == "CT" and len(p) == 4:                       # check-in: apply personal / condonation / clear
                toast = self.checkin_apply(chat_id, mid, int(p[1]), p[2], p[3])
            elif p[0] == "ED" and len(p) == 2:                       # attendance editor: open one earlier day
                self.tg.clear_buttons(chat_id, mid)
                self.open_edit(chat_id, date.fromisoformat(p[1]))
            elif p[0] == "EP" and len(p) == 1:
                self.tg.clear_buttons(chat_id, mid)
                self.edit_picker(chat_id)
            elif p[0] == "CB" and len(p) == 2:
                self.tg.set_buttons(chat_id, mid, self._checkin_buttons(chat_id, p[1]))
            elif p[0] == "CD" and len(p) == 2:
                self.tg.clear_buttons(chat_id, mid)
                self.checkin_summary(chat_id, p[1])
        except Exception:
            log.exception("callback error")
        finally:
            self.tg.answer_callback(cb["id"], toast)

    # =================================================================
    # Evening check-in: tap a class you missed, then choose personal leave / condonation
    # =================================================================
    def _resolve_course(self, chat_id: int, subject: str, code: str) -> tuple:
        c = _course_for(subject, self.store.courses(chat_id))
        return (c["course_name"], c.get("code", "")) if c else (subject, code)

    def _groups(self, chat_id: int, day: str):
        return ci.todays_classes(self.store.snapshot(self.store.get_user(chat_id)), day)

    def _checkin_buttons(self, chat_id: int, day: str) -> List[List[tuple]]:
        info = {i["course_name"]: i for i in self.store.leave_info(chat_id)}
        rows = []
        for i, (subject, sess) in enumerate(self._groups(chat_id, day)):
            name, _ = self._resolve_course(chat_id, subject, sess[0].course_code)
            cnt, kind = self.store.day_state(chat_id, name, day)
            short = name if len(name) <= 28 else name[:27].rstrip() + "…"
            tag = ""
            if name in info and info[name]["allowed"] is not None:
                tag = f"  ({info[name]['used']}/{info[name]['allowed']})"
            mark = "" if not cnt else ("PERSONAL · " if kind == "personal" else "CONDONATION · ")
            rows.append([(f"{mark}{deliver_time(sess[0].start)} · {short}{tag}", f"C|{i}|{day}")])
        if date.fromisoformat(day) < today():
            rows.append([("Pick another day", "EP")])
        rows.append([("Done", f"CD|{day}")])
        return rows

    def send_checkin(self, chat_id: int, day: date, manual: bool = False) -> None:
        s, tg = self.store, self.tg
        iso = day.isoformat()
        if day < config.TRACKING_START:
            if manual:
                self._blocked_before_start(chat_id, day)
            return
        if not self._groups(chat_id, iso):
            if manual:
                tg.send(chat_id, f"No classes on {_fmt_day(iso)} to check in.")
            return
        tg.send(chat_id, f"<b>Check-in · {day.strftime('%A, %d %b')}</b>\n"
                         "Tap a class you <b>missed</b>, then choose personal leave or condonation. "
                         "Anything you don't tap counts as attended. Press Done when you're finished.",
                self._checkin_buttons(chat_id, iso))
        s.mark_checkin(chat_id, iso)

    # =================================================================
    # Attendance editor: change misses for any earlier day (same taps as the evening check-in)
    # =================================================================
    def start_edit(self, chat_id: int, text: str) -> None:
        day = lv.explicit_day(text, today())
        if day is None:
            self.edit_picker(chat_id)
        else:
            self.open_edit(chat_id, day)

    def edit_picker(self, chat_id: int) -> None:
        d0, s = today(), self.store
        first = max(config.TRACKING_START, d0 - timedelta(days=21))
        days = [d for d in (d0 - timedelta(days=i) for i in range((d0 - first).days + 1)) if self._groups(chat_id, d.isoformat())]
        if not days:
            self.tg.send(chat_id, f"No classes to edit yet. Tracking starts on {config.TRACKING_START.strftime('%A, %d %b %Y')}.")
            return
        marked = {r["day"] for kind in ("personal", "condonation") for r in s.entries(chat_id, kind)}
        btns = [(f"{'• ' if d.isoformat() in marked else ''}{d.strftime('%a %d %b')}", f"ED|{d.isoformat()}") for d in days[:15]]
        rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
        self.tg.send(chat_id, "<b>Edit attendance</b>\nWhich day? A dot marks days where you logged a miss.\n"
                              "You can also type a date, like <i>edit 10 dec</i> or <i>edit last friday</i>.", rows)

    def open_edit(self, chat_id: int, day: date) -> None:
        iso = day.isoformat()
        if day > today():
            self.tg.send(chat_id, f"{_fmt_day(iso)} hasn't happened yet.")
        elif self._blocked_before_start(chat_id, day):
            pass
        elif not self._groups(chat_id, iso):
            self.tg.send(chat_id, f"No classes on {_fmt_day(iso)}.")
            self.edit_picker(chat_id)
        else:
            self.tg.send(chat_id, f"<b>Edit attendance · {day.strftime('%A, %d %b')}</b>\n"
                                  "Tap a class to change it: personal leave, condonation, or attended. "
                                  "A change applies to all of that course's sessions that day. Press Done when finished.",
                         self._checkin_buttons(chat_id, iso))

    def checkin_choose(self, chat_id: int, mid: int, idx: int, day: str) -> None:
        groups = self._groups(chat_id, day)
        if not (0 <= idx < len(groups)):
            return
        name, _ = self._resolve_course(chat_id, groups[idx][0], groups[idx][1][0].course_code)
        cnt, kind = self.store.day_state(chat_id, name, day)
        rows = [[("Mark as personal leave", f"CT|{idx}|{day}|p")], [("Condonation", f"CT|{idx}|{day}|c")]]
        if cnt:
            rows.append([("I attended it (clear)", f"CT|{idx}|{day}|x")])
        rows.append([("Back", f"CB|{day}")])
        self.tg.set_buttons(chat_id, mid, rows)

    def checkin_apply(self, chat_id: int, mid: int, idx: int, day: str, what: str) -> str:
        s = self.store
        groups = self._groups(chat_id, day)
        if not (0 <= idx < len(groups)) or date.fromisoformat(day) < config.TRACKING_START:
            return "That class is no longer on your timetable."
        subject, sess = groups[idx]
        name, code = self._resolve_course(chat_id, subject, sess[0].course_code)
        if what == "x":
            s.set_day_leave(chat_id, name, code, day, 0)
            toast = f"{name[:40]}: cleared"
        else:
            s.set_day_leave(chat_id, name, code, day, len(sess), KINDS[what])     # all that day's sessions of this course
            info = next((i for i in s.leave_info(chat_id) if i["course_name"] == name), None)
            toast = f"{KIND_LABEL[KINDS[what]].capitalize()}: {name[:32]}"
            if what == "p" and info:
                toast += f" · {lv.remaining_text(info)}"
        self.tg.set_buttons(chat_id, mid, self._checkin_buttons(chat_id, day))
        return toast

    def checkin_summary(self, chat_id: int, day: str) -> None:
        s, tg = self.store, self.tg
        info = {i["course_name"]: i for i in s.leave_info(chat_id)}
        personal, cond = [], []
        for subject, sess in self._groups(chat_id, day):
            name, _ = self._resolve_course(chat_id, subject, sess[0].course_code)
            n, kind = s.day_state(chat_id, name, day)
            if n:
                (personal if kind == "personal" else cond).append(name)
        label = _fmt_day(day)
        if not personal and not cond:
            tg.send(chat_id, f"All good. No misses logged for {label}.")
            return
        lines = [f"<b>Logged for {label}</b>", ""]
        for name in personal:
            i = info.get(name)
            lines.append(f"<b>{escape(name)}</b>: personal leave\n{lv.remaining_text(i) if i else ''}\n")
        for name in cond:
            lines.append(f"<b>{escape(name)}</b>: condonation\n")
        tg.send(chat_id, "\n".join(lines).rstrip())


def deliver_time(hhmm: str) -> str:
    if not hhmm:
        return "--"
    h, m = map(int, hhmm.split(":"))
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"
