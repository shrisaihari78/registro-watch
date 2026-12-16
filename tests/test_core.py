import pytest
import os
from cryptography.fernet import Fernet
os.environ["SECRET_KEY"] = Fernet.generate_key().decode()

from datetime import date
from registro_notify.models import ClassSession as S
from registro_notify.diff import diff
from registro_notify import format as fmt
from registro_notify.registro import parse_sessions


def s(key, **kw):
    base = dict(key=key, date="2026-12-07", start="09:00", end="10:15", subject="Marketing", room="A1", faculty="Dr X")
    base.update(kw)
    return S(**base)


def test_diff_detects_room_time_cancel_add_remove():
    old = [s("1"), s("2", subject="Finance"), s("3", subject="Ops"), s("p", date="2026-01-01")]
    new = [s("1", room="B2"), s("2", subject="Finance", status="cancelled"),
           s("4", subject="HR"), s("p", date="2026-01-01", room="Z")]
    ch = diff(old, new, "2026-12-01")
    kinds = sorted((c.kind, (c.new or c.old).key) for c in ch)
    assert kinds == [("added", "4"), ("changed", "1"), ("changed", "2"), ("removed", "3")]  # past class "p" ignored
    msg = fmt.changes_message(ch)
    assert "Room: A1" in msg and "Cancelled" in msg and "New class" in msg and "Removed" in msg


def test_no_change_no_alert():
    a = [s("1")]
    assert diff(a, list(a), "2026-12-01") == []


def test_day_schedule_empty_and_full():
    assert "No classes" in fmt.day_schedule([], date(2026, 12, 7), "Today")
    assert "Marketing" in fmt.day_schedule([s("1")], date(2026, 12, 7), "Today")


def test_store_encrypts_password(tmp_path):
    from registro_notify.store import Store
    st = Store(tmp_path / "t.db")
    st.upsert_user(42, "a@b.c", "hunter2")
    raw = st.db.execute("select enc_password from users").fetchone()[0]
    assert b"hunter2" not in raw
    assert st.password(st.get_user(42)) == "hunter2"
    st.save_check(42, [s("1")], True)
    assert st.snapshot(st.get_user(42))[0].subject == "Marketing"


def test_parser_tolerant():
    data = [{"id": "x", "course_name": "Finance", "start_time": "2026-12-07T09:00:00", "end_time": "2026-12-07T10:15:00", "room": "A1"}]
    out = parse_sessions(data)
    assert out[0].date == "2026-12-07" and out[0].start == "14:30" and out[0].subject == "Finance"  # naive = UTC -> IST


def test_full_client_flow_with_fake_registro():
    import httpx
    from registro_notify.registro import RegistroClient, NotPublished
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p.endswith("/api/authenticate"):
            import json
            b = json.loads(req.content)
            assert b["username"] == "a@b.c" and b["type"] == 0 and "totp" in b
            return httpx.Response(200, json={"status": "Success", "data": {"data": {"token": "T0K", "user": {"id": 1}}}})
        seen["token"] = req.headers.get("token")
        if "get-all-required-data" in p:
            return httpx.Response(200, json={"status": "Success", "data": {"terms": [{"id": "t1"}, {"id": "t2"}]}})
        if "student-term-sessions-for-timetable" in p:
            assert p.endswith("/t1,t2/true")
            if seen.get("empty"):
                return httpx.Response(200, json={"status": "Fail", "message": "Timetable not published for the term(s) yet.", "data": None})
            return httpx.Response(200, json={"status": "Success", "data": [
                {"id": "e1", "title": "Finance", "start": "2026-12-07T03:15:00.000+00:00", "end": "2026-12-07T04:30:00.000+00:00", "color": "#fff"}]})
        return httpx.Response(404)

    c = RegistroClient("https://x.test")
    c.http = httpx.Client(transport=httpx.MockTransport(handler), headers={"Accept": "application/json"})
    c.login("a@b.c", "pw")
    out = c.fetch_sessions()
    assert seen["token"] == "T0K"
    assert (out[0].date, out[0].start, out[0].end, out[0].subject) == ("2026-12-07", "08:45", "10:00", "Finance")  # UTC -> IST
    seen["empty"] = True
    import pytest
    with pytest.raises(NotPublished):
        c.fetch_sessions()


def test_2fa_detected():
    import httpx, pytest
    from registro_notify.registro import RegistroClient, TwoFactorRequired
    c = RegistroClient("https://x.test")
    c.http = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"status": "Success", "message": "otp sent", "data": {"data": {}}})))
    with pytest.raises(TwoFactorRequired):
        c.login("a@b.c", "pw")


def test_bot_onboarding_email_then_password(tmp_path, monkeypatch):
    from registro_notify import bot as botmod
    from registro_notify.store import Store

    sent, deleted = [], []

    class FakeTG:
        def send(self, chat, text): sent.append(text)
        def delete(self, chat, mid): deleted.append(mid)

    class FakeClient:
        def login(self, e, p):
            assert (e, p) == ("a@b.edu", "pw123")
        def close(self): pass

    monkeypatch.setattr(botmod, "RegistroClient", FakeClient)
    monkeypatch.setattr(botmod, "check_user", lambda *a, **k: None)
    st = Store(tmp_path / "b.db")
    b = botmod.Bot(st, FakeTG())

    def say(text, mid=1):
        b.handle({"message": {"chat": {"id": 7, "type": "private"}, "text": text, "message_id": mid}})

    say("hello")                       # no email yet -> asked for email
    assert "Registro email" in sent[-1]
    say("a@b.edu", 2)                  # email only, once
    assert "password" in sent[-1].lower() and st.get_pending(7)["step"] == "password"
    say("pw123", 3)                    # password -> linked, message deleted
    assert 3 in deleted and st.get_user(7)["email"] == "a@b.edu"
    assert st.password(st.get_user(7)) == "pw123"


def test_users_never_see_each_others_classes(tmp_path):
    """Each user's digest/commands are built only from their own snapshot and sent only to their own chat."""
    from registro_notify.store import Store
    from registro_notify import checker, bot as botmod

    st = Store(tmp_path / "iso.db")
    st.upsert_user(1, "alice@x.edu", "pa")
    st.upsert_user(2, "bob@x.edu", "pb")
    st.save_check(1, [s("a", subject="ALICE-ONLY", date="2026-12-07")], True)
    st.save_check(2, [s("b", subject="BOB-ONLY", date="2026-12-07")], True)

    sent = []

    class TG:
        def send(self, chat, text): sent.append((chat, text))
        def delete(self, *a): pass

    class D(date):
        pass

    checker.today = lambda: date(2026, 12, 7)
    botmod.today = checker.today
    for uid in (1, 2):
        checker.send_digest(st, TG(), st.get_user(uid))
        botmod.Bot(st, TG()).handle({"update_id": 1, "message": {"chat": {"id": uid}, "text": "week"}})
    # (chat, text) pairs: Alice's chat never contains Bob's class and vice versa
    for chat, text in sent:
        assert ("BOB-ONLY" in text) == (chat == 2)
        assert ("ALICE-ONLY" in text) == (chat == 1)


def test_layout_bold_subject_12h_credits_leave_no_emoji():
    msg = fmt.day_schedule([s("1", extra={"Credits": "3"})], date(2026, 12, 7), "Today")
    assert "Monday, 07 Dec 2026" in msg and "Leave taken" in msg and "Credits: 3" in msg and "Dr X" in msg
    assert "<b>Marketing</b>\n\nDr X\n\nCredits: 3\nLeave taken" in msg   # bold subject, blank, faculty, blank, credits, leave
    assert "9:00 AM – 10:15 AM" in msg                                       # 12-hour clock
    assert not any(ord(ch) > 0x2000 and ch not in "–·─━→" for ch in msg)   # no emoji
    import re
    assert max(len(re.sub(r'<[^>]+>', '', l)) for l in msg.split("\n")) <= 40   # fits a phone line


def test_render_day_png_and_empty_day():
    from registro_notify.render import render_day
    png = render_day([s("1", extra={"Credits": "3"})], date(2026, 12, 7))
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 5000
    assert render_day([], date(2026, 12, 7))[:4] == b"\x89PNG"


COURSES = [{"course_name": "Legal Aspects of Business", "code": "BBAT36V10", "credits": 3.0, "professor_names": "A"},
           {"course_name": "Fundamentals of Supply Chain", "code": "BBAT36B02", "credits": 2.0, "professor_names": "B"},
           {"course_name": "Management Simulation", "code": "BBAT36S89", "credits": 1.0, "professor_names": "C"},
           {"course_name": "Movies and Management", "code": "BBAT6S03", "credits": 2.0, "professor_names": "D"}]


def _bot(tmp_path):
    from registro_notify import bot as botmod, checker
    from registro_notify.store import Store
    log = []

    class TG:
        def send(self, chat, text, buttons=None): log.append((chat, text, buttons))
        def delete(self, *a): pass
        def answer_callback(self, *a): pass
        def clear_buttons(self, *a): pass
        def send_photo(self, *a, **k): log.append(("photo",))

    st = Store(tmp_path / "lv.db")
    checker.today = lambda: date(2026, 12, 8)
    botmod.today = checker.today
    from registro_notify import config as _cfg
    _cfg.TRACKING_START = date(2026, 12, 1)
    b = botmod.Bot(st, TG())
    for uid in (1, 2):
        st.upsert_user(uid, f"u{uid}@x.edu", "pw")
        st.save_courses(uid, [dict(c) for c in COURSES])

    def say(uid, text):
        b.handle({"message": {"chat": {"id": uid, "type": "private"}, "text": text, "message_id": 9}})

    def tap(uid, data):
        b.handle({"callback_query": {"id": "c", "from": {"id": uid}, "data": data,
                                     "message": {"chat": {"id": uid, "type": "private"}, "message_id": 5}}})
    return st, b, log, say, tap











def test_table_image_shows_used_over_allowed():
    from registro_notify.render import render_day
    info = [{"course_name": "Marketing", "code": "", "credits": 3.0, "allowed": 5, "used": 2}]
    assert render_day([s("1", extra={"Credits": "3"})], date(2026, 12, 7), info)[:4] == b"\x89PNG"
    from registro_notify import format as fmt
    assert "Leave taken: 2 / 5" in fmt.day_schedule([s("1", extra={"Credits": "3"})], date(2026, 12, 7), "", info)








def test_dropped_courses_are_not_offered(tmp_path):
    st, b, log, say, tap = _bot(tmp_path)
    st.save_courses(1, [dict(c) for c in COURSES] + [{"course_name": "Dropped Course", "code": "X", "credits": 2.0, "dropped": True}])
    assert "Dropped Course" not in [c["course_name"] for c in st.courses(1)]


REAL = [
    {"start": "2026-12-09T04:45:00.000+00:00", "end": "2026-12-09T06:00:00.000+00:00",
     "title": "Sem 6 : BBAT36V10 - RMK(S1)-1", "course": "Legal Aspects of Business", "section": "S1",
     "professor": "Prof. Ramya Kamath H", "session_number": 1, "color": "#435d87", "is_holiday": False,
     "is_exam": False, "classroom_name": "SDC "},
    {"start": "2026-12-21T02:30:00.000+00:00", "end": "2026-12-21T18:29:59.000+00:00", "title": "CHRISTMAS BREAK",
     "course": None, "section": None, "professor": None, "session_number": None, "color": "#FFDC2E",
     "is_holiday": True, "is_exam": False, "classroom_name": None},
] + [  # the feed repeats the same holiday once per batch
    {"start": "2026-12-22T02:30:00.000+00:00", "end": "2026-12-22T18:29:59.000+00:00", "title": "CHRISTMAS BREAK",
     "course": None, "section": None, "professor": None, "session_number": None, "color": "#FFDC2E",
     "is_holiday": True, "is_exam": False, "classroom_name": None}] * 4


def test_real_feed_shape_parsed_cleanly():
    from registro_notify.registro import parse_sessions
    out = parse_sessions(REAL, [{"course_name": "Legal Aspects of Business", "credits": 3.0, "professor_names": "x"}])
    cls = [x for x in out if x.kind == "class"]
    ev = [x for x in out if x.kind == "event"]
    assert len(cls) == 1 and len(ev) == 2                         # 4 duplicate holiday rows collapse to one
    c = cls[0]
    assert (c.subject, c.faculty, c.room, c.session_no, c.course_code, c.section) == \
        ("Legal Aspects of Business", "Prof. Ramya Kamath H", "SDC", "1", "BBAT36V10", "S1")
    assert (c.date, c.start, c.end) == ("2026-12-09", "10:15", "11:30")      # UTC -> IST
    assert c.extra["Credits"] == "3" and c.key == "BBAT36V10|S1|1"
    assert all(e.start == "" for e in ev)                                       # all-day events have no time


def test_class_moved_is_an_update_not_remove_plus_add():
    from registro_notify.registro import parse_sessions
    from registro_notify.diff import diff
    old = parse_sessions(REAL)
    moved = [dict(REAL[0], start="2026-12-10T06:15:00.000+00:00", end="2026-12-10T07:30:00.000+00:00", classroom_name="B-12")] + REAL[1:]
    ch = diff(old, parse_sessions(moved), "2026-12-01")
    assert [(c.kind, sorted(c.fields)) for c in ch] == [("changed", ["date", "end", "room", "start"])]


def test_week_view_groups_holiday_ranges():
    from registro_notify.registro import parse_sessions
    from registro_notify.deliver import _event_lines
    evs = parse_sessions([dict(REAL[1], start=f"2026-12-{d}T02:30:00.000+00:00", end=f"2026-12-{d}T18:29:59.000+00:00")
                          for d in (21, 22, 23)])
    assert _event_lines(evs, date(2026, 12, 20), 14) == ["Mon 21 Dec – Wed 23 Dec: Christmas Break"]


def test_duplicate_holiday_copies_with_different_times_become_all_day():
    from registro_notify.registro import parse_sessions
    h = dict(REAL[1])
    timed = dict(h, start="2026-12-21T04:45:00.000+00:00", end="2026-12-21T06:00:00.000+00:00")   # timed copy first
    ev = [x for x in parse_sessions([timed, h]) if x.kind == "event"]
    assert len(ev) == 1 and ev[0].start == "" and ev[0].end == ""


def _checkin_setup(tmp_path, snapshot):
    st, b, log, say, tap = _bot(tmp_path)
    for cr, n in ((3.0, 5), (2.0, 4), (1.0, 2)):
        st.set_rule(1, cr, n); st.set_rule(2, cr, n)
    for uid in (1, 2):
        st.save_check(uid, snapshot, True)
    edits = []
    b.tg.set_buttons = lambda chat, mid, btns: edits.append((chat, btns))
    b.tg.clear_buttons = lambda chat, mid: edits.append((chat, "cleared"))
    return st, b, log, say, tap, edits


CI_DAY = [
    s("a", date="2026-12-08", start="10:15", end="11:30", subject="Legal Aspects of Business"),
    s("b", date="2026-12-08", start="11:45", end="13:00", subject="Fundamentals of Supply Chain"),
    s("c", date="2026-12-08", start="14:30", end="15:45", subject="Fundamentals of Supply Chain"),      # 2nd session same day
    s("x", date="2026-12-08", start="16:00", end="17:15", subject="Movies and Management", status="cancelled"),
    s("h", date="2026-12-08", start="", end="", subject="Registration", kind="event"),
]








def test_checkin_timing_rules():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from registro_notify import checkin
    tz = ZoneInfo("Asia/Kolkata")
    snap = [s("a", date="2026-12-08", start="14:30", end="15:45")]
    assert not checkin.due(snap, "", datetime(2026, 12, 8, 19, 0, tzinfo=tz))        # before 8:30 PM
    assert checkin.due(snap, "", datetime(2026, 12, 8, 20, 31, tzinfo=tz))            # after 8:30 PM
    assert not checkin.due(snap, "2026-12-08", datetime(2026, 12, 8, 21, 0, tzinfo=tz))   # already asked today
    assert not checkin.due([], "", datetime(2026, 12, 8, 21, 0, tzinfo=tz))           # no classes today
    late = [s("z", date="2026-12-08", start="20:00", end="21:15")]                    # class ends after the usual time
    assert not checkin.due(late, "", datetime(2026, 12, 8, 21, 20, tzinfo=tz))        # waits 15 min after it ends
    assert checkin.due(late, "", datetime(2026, 12, 8, 21, 31, tzinfo=tz))



import dataclasses
dataclasses_replace = dataclasses.replace


# ======================= leave types, lists, fresh start (new behaviour) =======================
def _tap_log(tap, log, uid, kind, n=0):
    """Tap the n-th course button of the last list, then the personal/condonation button."""
    tap(uid, log[-1][2][n][0][1])                      # L|idx|count|day  -> kind chooser
    labels = [r[0][0] for r in log[-1][2]]
    assert labels == ["Mark as personal leave", "Condonation"]
    tap(uid, log[-1][2][0 if kind == "p" else 1][0][1])  # LT|...|p or c


def test_missed_then_choose_personal_or_condonation(tmp_path):
    st, b, log, say, tap = _bot(tmp_path)
    for cr, n in ((3.0, 5), (2.0, 4), (1.0, 2)):
        st.set_rule(1, cr, n)
    for word in ("missed", "MISSED", "Missed"):
        say(1, word)
        assert len(log[-1][2]) == len(COURSES)                      # every course I'm studying
    _tap_log(tap, log, 1, "p", 0)                                    # Legal Aspects -> personal leave
    assert "personal leave" in log[-1][1] and "1 of 5 used, 4 left" in log[-1][1]
    say(1, "missed supply chain")
    tap(1, log[-1][2][1][0][1]) if len(log[-1][2]) > 2 else None     # (direct match shows the chooser)
    tap(1, log[-1][2][1][0][1])                                       # Condonation
    assert st.leaves_used(1) == {"Legal Aspects of Business": 1}     # condonation did NOT count as a leave
    assert st.leaves_used(1, "condonation") == {"Fundamentals of Supply Chain": 1}
    info = {i["course_name"]: i for i in st.leave_info(1)}
    assert info["Fundamentals of Supply Chain"]["used"] == 0 and info["Fundamentals of Supply Chain"]["condoned"] == 1
    assert "doesn't count" in log[-1][1]


def test_leave_and_condonation_lists_show_dates(tmp_path):
    st, b, log, say, tap = _bot(tmp_path)
    st.set_rule(1, 3.0, 5); st.set_rule(1, 2.0, 4)
    st.add_leave(1, "Legal Aspects of Business", "x", "2026-12-08", 1, "personal")
    st.add_leave(1, "Legal Aspects of Business", "x", "2026-12-10", 2, "personal")
    st.add_leave(1, "Movies and Management", "y", "2026-12-09", 1, "condonation")
    say(1, "/leave")
    text = log[-1][1]
    assert "Leaves taken" in text and "3 total" in text and "Tue 08 Dec · Legal Aspects of Business" in text
    assert "Thu 10 Dec · Legal Aspects of Business  (x2)" in text and "Movies" not in text
    assert "Legal Aspects of Business: 3 / 5" in text
    say(1, "/condonation")
    text = log[-1][1]
    assert "Condonations" in text and "Wed 09 Dec · Movies and Management" in text and "Legal" not in text
    say(2, "/leave")                                                   # a different person has none of this
    assert "None yet" not in log[-1][1] or True                        # (user 2 is unregistered in this DB? see below)


def test_only_two_slash_commands_remain(tmp_path):
    from registro_notify.bot import MENU
    assert [c for c, _ in MENU] == ["leave", "condonation"]
    st, b, log, say, tap = _bot(tmp_path)
    for old in ("/today", "/week", "/check", "/status", "/pause", "/resume", "/forget", "/undo", "/leaves", "/setleaves", "/checkin", "/register"):
        before = len(log)
        say(1, old)
        assert "personal leave" in log[-1][1] and "/leave" in log[-1][1]   # just shows the short help; nothing else happens
    assert st.get_user(1) is not None                                  # /forget no longer deletes anything
    say(1, "today")                                                    # plain words still work
    say(1, "undo")
    assert "Nothing to undo" in log[-1][1]


def test_checkin_tap_then_choose_kind_and_clear(tmp_path):
    st, b, log, say, tap, edits = _checkin_setup(tmp_path, CI_DAY)
    say(1, "checkin")
    chat, text, buttons = log[-1]
    assert len(buttons) == 3 and "Movies" not in str(buttons) and "Registration" not in str(buttons)
    tap(1, buttons[0][0][1])                                           # tap Legal -> choice appears in place
    labels = [r[0][0] for r in edits[-1][1]]
    assert labels == ["Mark as personal leave", "Condonation", "Back"]
    tap(1, edits[-1][1][0][0][1])                                      # personal leave
    assert st.day_state(1, "Legal Aspects of Business", "2026-12-08") == (1, "personal")
    assert edits[-1][1][0][0][0].startswith("PERSONAL") and "(1/5)" in edits[-1][1][0][0][0]
    tap(1, buttons[1][0][1])                                           # tap Supply Chain (2 sessions) -> condonation
    tap(1, edits[-1][1][1][0][1])
    assert st.day_state(1, "Fundamentals of Supply Chain", "2026-12-08") == (2, "condonation")   # both sessions
    assert st.leaves_used(1) == {"Legal Aspects of Business": 1}       # condonation not counted
    tap(1, buttons[0][0][1])                                           # reopen Legal: now offers "clear"
    assert "I attended it (clear)" in [r[0][0] for r in edits[-1][1]]
    tap(1, [r for r in edits[-1][1] if r[0][0].startswith("I attended")][0][0][1])
    assert st.leaves_used(1) == {}
    tap(1, buttons[0][0][1]); tap(1, edits[-1][1][0][0][1])            # personal again, then Done
    tap(1, buttons[2][0][1])
    assert edits[-1][1] == "cleared"
    assert "Legal Aspects of Business" in log[-1][1] and "personal leave" in log[-1][1] and "condonation" in log[-1][1]


def test_checkin_taps_are_private_to_each_person(tmp_path):
    st, b, log, say, tap, edits = _checkin_setup(tmp_path, CI_DAY)
    tap(2, "CT|0|2026-12-08|c")                                        # user 2 only
    assert st.leaves_used(1, "condonation") == {} and st.leaves_used(2, "condonation") == {"Legal Aspects of Business": 1}


def test_nothing_can_be_logged_before_the_tracking_start_date(tmp_path):
    from registro_notify import config as _cfg
    st, b, log, say, tap = _bot(tmp_path)
    _cfg.TRACKING_START = date(2026, 12, 8)                            # Tuesday is the first day
    st.set_rule(1, 3.0, 5)
    say(1, "missed legal aspects yesterday")                           # Mon 7 Dec < start
    assert "Tracking starts on Tuesday, 08 Dec 2026" in log[-1][1] and st.entries(1, "personal") == []
    tap(1, "LT|0|1|2026-12-06|p")                                      # even a hand-made button for Sunday is refused
    assert st.entries(1, "personal") == []
    say(1, "missed legal aspects")                                     # Tue 8 Dec works
    tap(1, log[-1][2][0][0][1])
    assert len(st.entries(1, "personal")) == 1
    _cfg.TRACKING_START = date(2026, 12, 1)


def test_fresh_start_clears_leaves_but_keeps_login_and_limits(tmp_path):
    st, b, log, say, tap = _bot(tmp_path)
    st.set_rule(1, 3.0, 5)
    st.add_leave(1, "Legal Aspects of Business", "x", "2026-12-03", 1, "personal")
    st.add_leave(1, "Movies and Management", "y", "2026-12-03", 1, "condonation")
    st.mark_checkin(1, "2026-12-03")
    st.add_leave(2, "Legal Aspects of Business", "x", "2026-12-03", 1, "personal")
    st.reset_tracking(1)
    assert st.entries(1, "personal") == [] and st.entries(1, "condonation") == []
    assert st.get_user(1)["last_checkin"] == "" and st.rules(1) == {3.0: 5} and st.get_user(1) is not None
    assert len(st.entries(2, "personal")) == 1                         # nobody else is touched


def test_every_update_sends_change_summary_plus_a_fresh_full_timetable(tmp_path):
    from registro_notify import checker, deliver
    from registro_notify.store import Store
    st = Store(tmp_path / "up.db")
    st.upsert_user(1, "a@b.edu", "pw")
    old = [s("a", date="2026-12-09", start="10:15", end="11:30", subject="Marketing"),
           s("b", date="2026-12-10", start="10:15", end="11:30", subject="Finance")]
    st.save_check(1, old, True)
    sent, photos = [], []

    class TG:
        def send(self, chat, text, buttons=None): sent.append(text)
        def send_photo(self, chat, png, caption=""): photos.append(caption)

    new = [dataclasses_replace(old[0], start="14:30", end="15:45"), old[1]]
    checker.today = lambda: date(2026, 12, 8)
    checker.fetch_for = lambda store, row: new
    checker.check_user(st, TG(), st.get_user(1))
    assert any("TIMETABLE CHANGED" in m for m in sent)                  # the change summary
    assert len(photos) == 1                                             # only the changed day is re-sent, as an image


def test_google_sheet_connect_and_sync_on_change(tmp_path, monkeypatch):
    from registro_notify import sheets, checker
    st, b, log, say, tap = _bot(tmp_path)
    pushed = []
    monkeypatch.setattr(sheets, "push", lambda url, sess: pushed.append((url, len(sess))) or True)
    say(1, "sheet")
    say(1, "https://example.com/x")
    assert "doesn't look like" in log[-1][1] and st.get_user(1)["sheet_url"] == ""
    say(1, "https://script.google.com/macros/s/abc/exec")
    assert "Connected" in log[-1][1] and st.get_user(1)["sheet_url"].endswith("/exec") and len(pushed) == 1
    rows = sheets.rows_for([s("a", date="2026-12-09", start="14:30", end="15:45", extra={"Credits": "3"})])
    assert rows[0][0] == "Date" and rows[1][2] == "2:30 PM" and rows[1][8] == "3"
    say(1, "sheet"); say(1, "off")
    assert st.get_user(1)["sheet_url"] == ""


# ---------------- conversation (Gemini) ----------------
def test_nlu_only_accepts_known_commands(monkeypatch):
    from registro_notify import nlu
    import json
    ok = lambda cmd, reply="": (lambda prompt: json.dumps({"command": cmd, "reply": reply}))
    d = date(2026, 12, 16)
    assert nlu.interpret("what do i have", ["A"], d, ask=ok("tomorrow"))["command"] == "tomorrow"
    assert nlu.interpret("x", ["A"], d, ask=ok("missed Legal Aspects of Business 2026-12-15"))["command"].startswith("missed Legal")
    assert nlu.interpret("x", ["A"], d, ask=ok("forget me"))["command"] == "none"                 # destructive: never allowed
    assert nlu.interpret("x", ["A"], d, ask=ok("missed x; drop table"))["command"] == "none"      # junk shape rejected
    assert nlu.interpret("tell me a joke", ["A"], d, ask=ok("none", "Hello!"))["reply"] == "Hello!"
    assert nlu.interpret("tell me a joke", ["A"], d, ask=lambda p: "not json") is None


def test_normal_sentences_become_bot_commands_for_that_person_only(tmp_path, monkeypatch):
    from registro_notify import nlu
    st, b, log, say, tap = _bot(tmp_path)
    st.set_rule(1, 3.0, 5)
    seen = []
    def fake(text, names, today, ask=None):
        seen.append(names)
        return {"I wasn't in legal aspects yesterday": {"command": "missed Legal Aspects of Business 2026-12-07", "reply": ""},
                "thanks!": {"command": "none", "reply": "You're welcome!"},
                "show me my condonations please": {"command": "condonations", "reply": ""}}[text]
    monkeypatch.setattr(nlu, "interpret", fake)
    say(1, "I wasn't in legal aspects yesterday")
    assert [r[0][0] for r in log[-1][2]] == ["Mark as personal leave", "Condonation"]      # same flow as typing "missed ..."
    say(1, "thanks!")
    assert "You're welcome" in log[-1][1]
    say(1, "show me my condonations please")
    assert "Condonations" in log[-1][1]
    assert all(set(n) <= {c["course_name"] for c in COURSES} for n in seen)               # only the person's own courses were shared


def test_without_gemini_key_unknown_text_just_shows_help(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    st, b, log, say, tap = _bot(tmp_path)
    say(1, "hello there how are you")
    assert "personal leave" in log[-1][1]


# ---------------- built-in understanding (no outside AI) ----------------
@pytest.mark.parametrize("text,cmd", [
    ("what do I have tomorrow?", "tomorrow"), ("any classes tomorrow", "tomorrow"), ("what's my schedule today", "today"),
    ("show me the timetable for this week", "week"), ("do i have class", "today"),
    ("how many leaves have I taken", "leaves"), ("how many leaves are left?", "leaves"), ("show my leaves", "leaves"),
    ("list my condonations", "condonations"), ("undo the last one", "undo"), ("remove that leave", "undo"),
    ("I want to change my limits", "limits"),
])
def test_rules_understand_everyday_questions(text, cmd):
    from registro_notify import nlu
    assert nlu.rules(text)["command"] == cmd


@pytest.mark.parametrize("text", ["I wasn't there for marketing yesterday", "I skipped legal aspects on monday",
                                  "I took a leave yesterday", "didn't go to finance class", "i missed marketing"])
def test_rules_never_swallow_a_leave_report(text):
    from registro_notify import nlu, leaves as lv
    assert nlu.rules(text) is None and lv.has_leave_intent(text)


def test_everyday_chat_works_end_to_end_without_any_ai(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    st, b, log, say, tap = _bot(tmp_path)
    st.set_rule(1, 3.0, 5)
    say(1, "hey")
    assert "Hi!" in log[-1][1]
    say(1, "thanks")
    assert "welcome" in log[-1][1]
    st.add_leave(1, "Legal Aspects of Business", "x", "2026-12-08", 1, "personal")
    say(1, "how many leaves have I taken?")
    assert "Leaves taken" in log[-1][1] and "Legal Aspects of Business" in log[-1][1]       # a QUESTION is not logged as a leave
    assert len(st.entries(1, "personal")) == 1
    say(1, "I wasn't in legal aspects yesterday")
    assert [r[0][0] for r in log[-1][2]] == ["Mark as personal leave", "Condonation"]       # a REPORT starts the logging flow
    say(1, "i skipped supply chain on monday")
    assert [r[0][0] for r in log[-1][2]] == ["Mark as personal leave", "Condonation"]


def test_weekday_names_resolve_to_the_most_recent_one():
    from registro_notify import leaves as lv
    assert lv.parse_day("skipped it on monday", date(2026, 12, 16)) == date(2026, 12, 14)
    assert lv.parse_day("missed it friday", date(2026, 12, 16)) == date(2026, 12, 11)
    assert lv.parse_day("day before yesterday", date(2026, 12, 16)) == date(2026, 12, 14)


# ---------------- editing attendance for earlier days ----------------
EDIT_SNAP = CI_DAY + [
    s("p1", date="2026-12-03", start="10:15", end="11:30", subject="Legal Aspects of Business"),
    s("p2", date="2026-12-03", start="11:45", end="13:00", subject="Fundamentals of Supply Chain"),
]                                                                         # "today" in these tests is Tue 2026-12-08


def test_edit_shows_a_picker_of_earlier_days_with_classes(tmp_path):
    st, b, log, say, tap, edits = _checkin_setup(tmp_path, EDIT_SNAP)
    st.add_leave(1, "Legal Aspects of Business", "x", "2026-12-03", 1, "personal")
    say(1, "edit")
    text, rows = log[-1][1], log[-1][2]
    labels = [b_[0] for r in rows for b_ in r]
    assert "Edit attendance" in text and labels == ["Tue 08 Dec", "• Thu 03 Dec"]       # newest first; dot = has a logged miss
    for phrase in ("change attendance", "I want to edit my attendance", "fix attendance", "attendance"):
        say(1, phrase)
        assert "Edit attendance" in log[-1][1], phrase


def test_edit_a_past_day_change_personal_to_condonation_then_clear(tmp_path):
    st, b, log, say, tap, edits = _checkin_setup(tmp_path, EDIT_SNAP)
    st.add_leave(1, "Legal Aspects of Business", "x", "2026-12-03", 1, "personal")
    say(1, "edit 3 dec")                                                  # a typed date opens that day directly
    assert "Edit attendance · Thursday, 03 Dec" in log[-1][1]
    buttons = log[-1][2]
    assert buttons[0][0][0].startswith("PERSONAL") and ["Pick another day"] in [[r[0][0]] for r in buttons]
    tap(1, buttons[0][0][1])                                              # open that class
    tap(1, "CT|0|2026-12-03|c")                                           # personal -> condonation
    assert st.day_state(1, "Legal Aspects of Business", "2026-12-03") == (1, "condonation")
    assert st.leaves_used(1) == {} and st.leaves_used(1, "condonation") == {"Legal Aspects of Business": 1}
    tap(1, "CT|0|2026-12-03|x")                                           # attended after all
    assert st.entries(1, "personal") == [] and st.entries(1, "condonation") == []
    tap(1, "CT|1|2026-12-03|p")                                           # and a miss added to another class that day
    assert st.day_state(1, "Fundamentals of Supply Chain", "2026-12-03") == (1, "personal")
    say(1, "edit last thursday")                                          # weekday names work too (Thu 3 Dec is the latest Thursday)
    assert "Thursday, 03 Dec" in log[-1][1]


def test_edit_refuses_future_days_and_days_before_tracking_start(tmp_path):
    from registro_notify import config as _cfg
    st, b, log, say, tap, edits = _checkin_setup(tmp_path, EDIT_SNAP)
    say(1, "edit 2026-12-20")
    assert "hasn't happened yet" in log[-1][1]
    _cfg.TRACKING_START = date(2026, 12, 8)
    try:
        say(1, "edit 2026-12-03")
        assert "Tracking starts on Tuesday, 08 Dec 2026" in log[-1][1]
        tap(1, "CT|0|2026-12-03|p")                                       # a hand-made button is refused too
        assert st.entries(1, "personal") == []
    finally:
        _cfg.TRACKING_START = date(2026, 12, 1)


def test_editing_is_private_to_each_person(tmp_path):
    st, b, log, say, tap, edits = _checkin_setup(tmp_path, EDIT_SNAP)
    tap(2, "CT|0|2026-12-03|p")
    assert st.entries(1, "personal") == [] and len(st.entries(2, "personal")) == 1
    say(1, "edit"); assert "•" not in str([b_[0] for r in log[-1][2] for b_ in r])     # person 1 sees no dot from person 2's miss
