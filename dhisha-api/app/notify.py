"""Tell a counsellor on WhatsApp what a student wants, right when it happens.

When someone on the website chat or WhatsApp asks for a counsellor (or when a callback is booked), Disha sends that
counsellor a short WhatsApp message: who the student is, their number, which channel, what they are asking, and
the last few things they said. The counsellor can then message or call the student straight away.

Meta only lets a business start a conversation with an approved template, so create a Utility template once
(WhatsApp Manager -> Message templates), named as WA_TEMPLATE_COUNSELLOR_ALERT, with this body:

    Hi {{1}}, a student needs you. Name: {{2}}. Number: {{3}}. Via: {{4}}. Asking: {{5}}. Last messages: {{6}}.
    Please reach out to them, or see the enquiry in the admin portal.

If the counsellor has messaged the business number in the last 24 hours, a plain text is sent instead (more
readable, no template needed). NOTIFY_COUNSELLORS=false turns all of this off.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .db import Message, Staff

log = logging.getLogger(__name__)

_WS = re.compile(r"\s+")


def _clean(s: str, limit: int) -> str:
    """Template parameters: one line, no newlines/tabs, a few hundred characters at most."""
    s = _WS.sub(" ", (s or "").strip())
    return (s[: limit - 1] + "…") if len(s) > limit else (s or "-")


def recent_student_lines(db: Session, conversation_id: str, n: int = 6) -> str:
    rows = db.scalars(select(Message).where(Message.conversation_id == conversation_id, Message.role == "user")
                      .order_by(Message.id.desc()).limit(n)).all()
    return " | ".join(_clean(m.content, 120) for m in reversed(rows))


def _course_of(db: Session, conversation_id: str) -> str:
    """Course the person showed interest in: the conversation's course if it records one, else the latest lead's."""
    from .db import Conversation, Course, Lead
    try:
        conv = db.get(Conversation, conversation_id)
        cid = getattr(conv, "course_id", None) if conv else None
        if not cid and conv and conv.phone:
            lead = db.scalars(select(Lead).where(Lead.phone == conv.phone, Lead.course_id.isnot(None))
                              .order_by(Lead.id.desc())).first()
            cid = lead.course_id if lead else None
        if cid:
            c = db.get(Course, cid)
            return c.name if c else str(cid)
    except Exception:
        pass
    return ""


def counsellor(db: Session, staff: Staff | None, *, conversation_id: str, channel: str, student_name: str | None,
               student_phone: str | None, asking: str, when: str = "") -> bool:
    """WhatsApp the consultant a brief: who, number, channel, course of interest, what they want, preferred time,
    and the student's last messages. Never raises: a failed alert must not break the student's conversation."""
    if not settings.notify_counsellors:
        return False
    to = settings.consultant_phone or (staff.phone if staff else "")
    if not to:
        return False
    try:
        return _counsellor(db, staff, to, conversation_id=conversation_id, channel=channel, student_name=student_name,
                           student_phone=student_phone, asking=asking, when=when)
    except Exception as e:          # an alert must never break the student's request
        log.warning("consultant alert skipped: %s", e)
        return False


def _counsellor(db: Session, staff, to: str, *, conversation_id: str, channel: str, student_name: str | None,
                student_phone: str | None, asking: str, when: str = "") -> bool:
    from . import whatsapp
    via = {"call": "phone call", "wa": "WhatsApp", "web": "website chat"}.get(channel, channel)
    first = "there" if settings.consultant_phone else ((staff.name or "").split()[0] if staff and staff.name else "there")
    name = _clean(student_name or "not given", 60)
    phone = _clean(student_phone or "not given", 30)
    course = _clean(_course_of(db, conversation_id) or "not chosen yet", 60)
    last = _clean(recent_student_lines(db, conversation_id) or "-", 400)
    ask = _clean(asking, 200)
    pref = _clean(when or "-", 60)
    text = (f"Hi {first}, a student needs you.\nName: {name}\nNumber: {phone}\nVia: {via}\nCourse: {course}\n"
            f"Asking: {ask}\nPreferred time: {pref}\nTheir messages: {last}\n"
            f"Please reach out to them, or see the enquiry in the admin portal.")
    try:
        try:   # inside a 24-hour window with the consultant this is the nicer message
            whatsapp.send_text(db, to, text)
            return True
        except RuntimeError:
            if not settings.wa_template_counsellor_alert:
                raise
            whatsapp.send_template(db, to, settings.wa_template_counsellor_alert,
                                   [first, name, phone, via, f"{ask} (course: {course}; time: {pref})", last])
            return True
    except Exception as e:
        log.warning("could not WhatsApp the consultant: %s", e)
        return False


def online_counsellors(db: Session) -> list[Staff]:
    return list(db.scalars(select(Staff).where(Staff.status == "online")).all())


def _consultant_number() -> str:
    return settings.consultant_phone or ""


def callback_request(db: Session, cb) -> bool:
    """WhatsApp the consultant every call-back request with Yes / No buttons: student's name, number, channel,
    what they are asking, their preferred time. Her tap comes back through the webhook (consultant_answer)."""
    to = _consultant_number()
    if not settings.notify_counsellors or not to:
        return False
    from . import whatsapp
    via = {"call": "phone call", "wa": "WhatsApp", "web": "website chat"}.get(cb.channel, cb.channel)
    when = cb.callback_at.strftime("%a %d %b, %I:%M %p").replace(" 0", " ") if cb.callback_at else (cb.callback_label or "not fixed")
    last = recent_student_lines(db, cb.conversation_id) or "-"
    body = (f"*Call back request #{cb.id}*\n"
            f"Name: {cb.name or 'not given'}\n"
            f"Number: {cb.phone}\n"
            f"Via: {via}\n"
            f"Asking about: {_clean(cb.reason, 200)}\n"
            f"Last messages: {_clean(last, 300)}\n"
            f"Preferred time: *{when}*\n\n"
            f"Can you take this call at that time?")
    buttons = [{"id": f"cb:{cb.id}:yes", "title": "Yes, I will call"},
               {"id": f"cb:{cb.id}:no", "title": "No, not available"}]
    try:
        try:
            whatsapp.send_buttons(db, to, body, buttons)
        except RuntimeError:          # outside the 24h window: template (no buttons), she can reply "yes 12" / "no 12"
            if not settings.wa_template_counsellor_alert:
                raise
            whatsapp.send_template(db, to, settings.wa_template_counsellor_alert,
                                   ["there", _clean(cb.name or "not given", 60), _clean(cb.phone, 30), via,
                                    _clean(f"call back {when}: {cb.reason}", 200), _clean(last, 300)])
        return True
    except Exception as e:
        log.warning("could not WhatsApp the consultant about callback %s: %s", cb.id, e)
        return False


def is_consultant(phone_digits: str) -> bool:
    c = "".join(ch for ch in _consultant_number() if ch.isdigit())
    return bool(c) and phone_digits.endswith(c[-10:])


def consultant_answer(db: Session, text: str) -> str:
    """The consultant replied on WhatsApp: a button id 'cb:<id>:yes|no', or words like 'yes 12' / 'no'.
    Updates the callback and tells the student. Returns what to answer the consultant."""
    import re
    from .db import Callback
    from . import whatsapp, callbacks
    m = re.match(r"cb:(\d+):(yes|no)$", text.strip(), re.I)
    if m:
        cb_id, ans = int(m.group(1)), m.group(2).lower()
    else:
        w = re.match(r"\s*(yes|ok|okay|no|not)\b\s*#?(\d+)?", text, re.I)
        if not w:
            return ("Hi, this is Disha's alert line. Reply to a call-back request with its buttons, or type "
                    "'yes 12' / 'no 12' using the request number.")
        ans = "no" if w.group(1).lower() in ("no", "not") else "yes"
        if w.group(2):
            cb_id = int(w.group(2))
        else:
            latest = db.query(Callback).filter(Callback.status.in_(("scheduled", "manual", "calling")), Callback.consultant_reply == "") \
                       .order_by(Callback.id.desc()).first()
            if not latest:
                return "There is no pending call-back request right now."
            cb_id = latest.id
    cb = db.get(Callback, cb_id)
    if not cb:
        return f"I can't find call-back request #{cb_id}."
    cb.consultant_reply = ans
    when = cb.callback_at.strftime("%a %d %b at %I:%M %p").replace(" 0", " ") if cb.callback_at else cb.callback_label
    student_msg = None
    if ans == "yes":
        student_msg = f"Good news: our consultant has confirmed your call back on {when}. We will call you on {cb.phone}."
        reply = f"Thanks. Request #{cb.id} ({cb.name or cb.phone}) is confirmed for {when}; Disha will connect the call then."
    else:
        cb.status = "declined"
        alts = ", ".join(t.strftime("%I:%M %p").lstrip("0") + ("" if cb.callback_at and t.date() == cb.callback_at.date() else t.strftime(" on %a %d %b"))
                         for t in callbacks.free_times(cb.callback_at or datetime.now()))
        student_msg = (f"Sorry, our consultant is not available on {when}. Could you share another time? "
                       f"Free slots: {alts}.")
        reply = f"Noted. Request #{cb.id} ({cb.name or cb.phone}) is cancelled and the student has been asked for another time."
    db.commit()
    if student_msg and cb.phone:
        try:
            whatsapp.send_text(db, cb.phone, student_msg)
        except Exception as e:          # website/phone students may be outside WhatsApp's window; the team follows up
            log.warning("could not tell the student about callback %s: %s", cb.id, e)
            reply += " (I could not reach the student on WhatsApp; please contact them directly.)"
    return reply
