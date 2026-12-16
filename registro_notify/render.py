"""Render one day's timetable as a real table image (PNG).

Columns:  TIME | COURSE (bold) + faculty | CREDITS / LEAVE TAKEN (stacked, separated by a line)
"""
from __future__ import annotations

import io
from datetime import date
from typing import List, Optional

from PIL import Image, ImageDraw, ImageFont

from .models import ClassSession

W = 1080
M = 24                                   # outer margin
X_TIME, X_COURSE, X_RIGHT = M, M + 190, W - M - 270
BG, GRID, HEAD_BG, ZEBRA = "#ffffff", "#c9d1e0", "#1f3a68", "#f4f7fc"
INK, MUTED, RED, AMBER = "#111827", "#4b5563", "#b91c1c", "#b45309"

_REG = ["/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans.ttf"]
_BOLD = ["/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Bold.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"]


def _font(paths: List[str], size: int) -> ImageFont.ImageFont:
    for p in paths:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _fmt12(hhmm: str) -> str:
    h, m = map(int, hhmm.split(":"))
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int) -> List[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=font) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines or [""]


def render_day(sessions: List[ClassSession], d: date, leave_info: Optional[List[dict]] = None) -> bytes:
    todays = sorted((s for s in sessions if s.date == d.isoformat()), key=lambda s: s.start)
    f_title, f_head = _font(_BOLD, 40), _font(_BOLD, 24)
    f_b, f_r, f_s = _font(_BOLD, 32), _font(_REG, 29), _font(_REG, 23)
    f_val = _font(_BOLD, 34)

    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    course_w = X_RIGHT - X_COURSE - 2 * 18
    LH_B, LH_R = 42, 38

    rows = []                                           # precompute each row's layout + height
    for s in todays:
        if s.kind == "event":                            # holiday / workshop / registration: one merged note row
            wrapped = _wrap(probe, s.subject, f_b, W - 2 * M - 2 * 18 - 190)
            rows.append((s, wrapped, [], max(96, 30 + len(wrapped) * LH_B + 20)))
            continue
        subj = _wrap(probe, s.subject, f_b, course_w)
        fac = _wrap(probe, s.faculty or "Faculty not listed", f_r, course_w)
        extra = 1 if s.status == "cancelled" else 0
        h_course = 18 + (len(subj) + extra) * LH_B + 16 + len(fac) * LH_R + 18
        rows.append((s, subj, fac, max(h_course, 210)))

    title_h, head_h = 96, 52
    body_h = sum(r[3] for r in rows) if rows else 120
    H = title_h + head_h + body_h + M
    img = Image.new("RGB", (W, H), BG)
    dr = ImageDraw.Draw(img)

    # title
    dr.text((M, 22), d.strftime("%A, %d %B %Y"), font=f_title, fill=INK)
    n = sum(1 for x in todays if x.kind != "event")
    sub = f"{n} class{'es' if n != 1 else ''}" if n else "No classes"
    dr.text((W - M - dr.textlength(sub, font=f_r), 34), sub, font=f_r, fill=MUTED)

    # header
    y = title_h
    dr.rectangle([M, y, W - M, y + head_h], fill=HEAD_BG)
    for x, label in ((X_TIME, "TIME"), (X_COURSE, "COURSE & FACULTY"), (X_RIGHT, "CREDITS / LEAVE")):
        dr.text((x + 16, y + 13), label, font=f_head, fill="#ffffff")
    y += head_h

    if not rows:
        dr.rectangle([M, y, W - M, y + 120], outline=GRID, width=2)
        dr.text((M + 24, y + 38), "No classes", font=f_r, fill=MUTED)
    for i, (s, subj, fac, h) in enumerate(rows):
        if s.kind == "event":
            dr.rectangle([M, y, W - M, y + h], fill="#fff4dc")
            dr.text((X_TIME + 16, y + 20), "NOTE" if not s.start else _fmt12(s.start), font=f_head, fill="#92400e")
            dr.text((X_TIME + 16, y + 48), "all day" if not s.start else "", font=f_s, fill="#92400e")
            cy = y + 22
            for ln in subj:
                dr.text((X_COURSE + 18 - 0, cy), ln, font=f_b, fill="#78350f")
                cy += LH_B
            dr.line([M, y + h, W - M, y + h], fill=GRID, width=2)
            y += h
            continue
        dr.rectangle([M, y, W - M, y + h], fill=ZEBRA if i % 2 else BG)
        # time column
        ty = y + 22
        dr.text((X_TIME + 16, ty), _fmt12(s.start) if s.start else "--", font=f_b, fill=INK)
        dr.text((X_TIME + 16, ty + 46), "to", font=f_s, fill=MUTED)
        dr.text((X_TIME + 16, ty + 80), _fmt12(s.end) if s.end else "--", font=f_b, fill=INK)
        # course column
        cy = y + 18
        if s.status == "cancelled":
            dr.text((X_COURSE + 18, cy), "CANCELLED", font=f_b, fill=RED)
            cy += LH_B
        for ln in subj:
            dr.text((X_COURSE + 18, cy), ln, font=f_b, fill=RED if s.status == "cancelled" else INK)
            cy += LH_B
        cy += 16
        for ln in fac:
            dr.text((X_COURSE + 18, cy), ln, font=f_r, fill=MUTED)
            cy += LH_R
        # right column: credits, line, leave taken
        mid = y + h // 2
        credits = s.extra.get("Credits") or "–"
        dr.text((X_RIGHT + 18, y + 18), "Credits", font=f_s, fill=MUTED)
        dr.text((X_RIGHT + 18, y + 18 + 30), credits, font=f_val, fill=INK)
        dr.line([X_RIGHT, mid, W - M, mid], fill=GRID, width=2)
        dr.text((X_RIGHT + 18, mid + 18), "Leave taken", font=f_s, fill=MUTED)
        from .registro import _course_for
        li = _course_for(s.subject, leave_info or [])
        if li is None:
            txt, col = "–", INK
        elif li["allowed"] is None:
            txt, col = f"{li['used']}", INK
        else:
            txt = f"{li['used']} / {li['allowed']}"
            left = li["allowed"] - li["used"]
            col = RED if left <= 0 else (AMBER if left == 1 else INK)
        dr.text((X_RIGHT + 18, mid + 18 + 30), txt, font=f_val, fill=col)
        # row border
        dr.line([M, y + h, W - M, y + h], fill=GRID, width=2)
        y += h

    # vertical grid lines + outer border
    ys = title_h + head_h
    for (rs, _a, _b, rh) in rows:
        if rs.kind != "event":
            for x in (X_COURSE, X_RIGHT):
                dr.line([x, ys, x, ys + rh], fill=GRID, width=2)
        ys += rh
    dr.line([M, title_h + head_h, M, y], fill=GRID, width=2)
    dr.line([W - M, title_h + head_h, W - M, y], fill=GRID, width=2)

    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
