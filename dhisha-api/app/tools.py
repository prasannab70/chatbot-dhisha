"""The nine receptionist tools. One place for business logic: the HTTP router, the
agent loop and the HTTP tool routes both call these functions."""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, time, timedelta
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import lms, names, whatsapp
from .config import settings
from .db import Appointment, Callback, Conversation, Course, DemoSlot, Handoff, Lead, Message, MessageLog, Staff, WorkingHours
from .schemas import (
    BookIn, BrochureIn, CallbackIn, CoursesIn, DirectionsIn, HandoffIn, SlotsIn, ToolContext,
)

OFFICE_LATLNG = (12.9828, 77.7571)  # Arya Hub Mall, Hope Farm junction (approx.)
log = logging.getLogger(__name__)

DEST = quote(settings.office_address)


class ToolError(Exception):
    """Raised for caller-facing problems; the agent receives the message and carries on."""


# ---------- helpers ----------

def _fmt_time(t: time) -> str:
    return t.strftime("%I:%M %p").lstrip("0")


def _fmt_date(d: date) -> str:
    return d.strftime("%a, %d %b")


def _parse_date(s: str) -> date:
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise ToolError(f"Date must be YYYY-MM-DD, got '{s}'")


def _parse_time(s: str) -> time:
    s = s.strip().upper()
    for fmt in ("%H:%M", "%I:%M %p", "%I %p", "%I%p", "%H"):
        try:
            return datetime.strptime(s, fmt).time()
        except ValueError:
            pass
    raise ToolError(f"Time must be HH:MM (24h), got '{s}'")


def _norm_phone(p: str | None) -> str | None:
    if not p:
        return None
    from .speech import spoken_digits
    d = re.sub(r"\D", "", spoken_digits(str(p)))
    if len(d) == 12 and d.startswith("91"):
        d = d[2:]
    if len(d) != 10 or d[0] not in "6789":
        raise ToolError(f"'{p}' does not look like an Indian mobile number; ask the caller to repeat it")
    return "+91 " + d[:5] + " " + d[5:]


def _active_staff(db: Session) -> list[Staff]:
    rows = [s for s in db.scalars(select(Staff)).all() if s.takes_bookings]
    if settings.consultant_phone:
        return [s for s in rows if s.name == "Consultant"] or rows[:1]
    return rows


def find_staff(db: Session, name: str | None) -> Staff | None:
    if settings.consultant_phone:          # single-consultant mode: whoever they ask for, it is the consultant
        return next((s for s in _active_staff(db) if s.name == "Consultant"), None) or \
               next(iter(_active_staff(db)), None)
    if not name:
        return None
    n = name.lower().strip()
    rows = db.scalars(select(Staff)).all()
    for s in rows:
        if s.name.lower() == n:
            return s
    for s in rows:
        parts = s.name.lower().split()
        if any(p in n or n in p for p in parts if len(p) > 2):
            return s
    return None


def find_course(db: Session, q: str | None) -> Course | None:
    if not q:
        return None
    n = q.lower().strip()
    rows = _active_courses(db)
    for c in rows:
        if c.id == n or c.name.lower() == n:
            return c
    for c in rows:
        if n in c.name.lower() or c.name.lower().split()[0] in n:
            return c
    return None


def _slots_counselling(db: Session, staff: Staff, d: date) -> list[time]:
    if staff.status == "out" and d == date.today():
        return []  # "Out" today blocks today's slots
    hours = db.scalars(select(WorkingHours).where(WorkingHours.staff_id == staff.id, WorkingHours.weekday == d.weekday())).all()
    if not hours:
        return []
    taken = {a.time for a in db.scalars(select(Appointment).where(
        Appointment.staff_id == staff.id, Appointment.date == d, Appointment.status == "confirmed")).all()}
    now = datetime.now()
    out: list[time] = []
    step = timedelta(minutes=settings.slot_minutes)
    for h in hours:
        cur = datetime.combine(d, h.start)
        end = datetime.combine(d, h.end)
        while cur + step <= end:
            t = cur.time()
            if t not in taken and cur > now + timedelta(minutes=30):
                out.append(t)
            cur += step
    return out


def _slots_demo(db: Session, d: date) -> list[time]:
    rows = db.scalars(select(DemoSlot).where(DemoSlot.weekday == d.weekday())).all()
    out = []
    for r in rows:
        booked = db.scalars(select(Appointment).where(
            Appointment.type == "demo", Appointment.date == d, Appointment.time == r.start,
            Appointment.status == "confirmed")).all()
        if len(booked) < r.capacity and datetime.combine(d, r.start) > datetime.now():
            out.append(r.start)
    return out


# ---------- the tools ----------

def _channel_code(ctx: ToolContext) -> str:
    """web | wa | call - how this person reached Disha (for the admin portal's source and follow-up channel)."""
    if ctx.channel == "call":
        return "call"
    return "wa" if (ctx.conversation_id or "").startswith("wa:") else "web"


def save_caller(db: Session, name: str | None, phone: str | None, ctx: ToolContext) -> dict:
    """Record the caller's name/number on the conversation and as a lead (once)."""
    conv = db.get(Conversation, ctx.conversation_id)
    if conv is None:
        raise ToolError("conversation not found")
    if name:
        conv.caller_name = names.person(name)   # always stored in English letters
    if phone:
        conv.phone = _norm_phone(phone)
    if conv.phone and not conv.phone.startswith("unknown"):
        exists = db.scalar(select(Lead).where(Lead.phone == conv.phone, Lead.note == "enquiry"))
        if not exists:
            db.add(Lead(name=conv.caller_name, phone=conv.phone, source="bot_call" if ctx.channel == "call" else "bot_chat", note="enquiry"))
            lms.queue(db, name=conv.caller_name, phone=conv.phone, channel=_channel_code(ctx), kind="enquiry",
                      note="gave their contact details", conversation_id=ctx.conversation_id)
    db.commit()
    return {"caller_name": conv.caller_name or None, "caller_phone": None if conv.phone.startswith("unknown") else conv.phone}


def _active_courses(db: Session) -> list[Course]:
    rows = db.scalars(select(Course)).all()
    active = [c for c in rows if getattr(c, "active", True) is not False]
    return active or rows


def get_courses(db: Session, inp: CoursesIn) -> list[dict]:
    from .knowledge import NOT_ANNOUNCED
    from . import course_docs
    q = inp.query.lower().strip()
    rows = _active_courses(db)
    if q:
        rows = [c for c in rows if q in c.name.lower() or q in (c.suited_for or "").lower() or q == c.id
                or q in (c.details or "").lower()]
        # a course NAMED after the query ("Power BI" for "power") comes before one that only mentions it in its details
        rows.sort(key=lambda c: 0 if (q in c.name.lower() or q == c.id) else 1)
    return [{
        "id": c.id, "track": c.track, "name": c.name,
        "duration": c.duration_text or (f"{c.duration_weeks} weeks" if c.duration_weeks else "not published"),
        "fee": ((course_docs.fee_text(course_docs.get(c.id)) if course_docs.get(c.id) else f"Rs {c.fee_inr:,}") if c.fee_inr
                else "not published on the website; our consultant will share it") if settings.quote_fees
               else "shared by our consultant (give the consultant's number; do not quote a figure)",
        "brochure": c.brochure_url or "",
        "mode_and_timings": c.mode or "not published on the website; our consultant will share them",
        "next_batch": c.next_batch.isoformat() if c.next_batch and c.next_batch != NOT_ANNOUNCED else "not announced yet",
        "suited_for": c.suited_for, "what_you_learn": c.details or "",
    } for c in rows]


def get_available_staff(db: Session) -> list[dict]:
    """Who can be reached, with live status and the number to call. In single-consultant mode this is one entry."""
    out = []
    for s in _active_staff(db):
        label = settings.consultant_name if settings.consultant_phone else s.name
        out.append({"name": label, "status": s.status, "free_now": s.status == "online",
                    "phone": s.phone or settings.office_phone, **({} if settings.consultant_phone else {"role": s.role})})
    return out


# ---- Booking guardrails: enforced here, so a weaker model cannot skip them ----
_YES = re.compile(r"\b(yes|yeah|yea|yep|yup|ya|haan|haa|han|ha ji|ji|ok|okay|okk|okey|sure|confirm|confirmed|go ahead|proceed|"
                  r"book it|please do|do it|correct|right|fine|done|perfect|sounds good|theek|thik|chalega|absolutely|of course)\b")
_NO = re.compile(r"\b(no|nope|nah|not|don'?t|do not|wait|hold on|cancel|change|wrong|instead|nahi|nahin|mat|stop)\b")


def is_clear_yes(text: str) -> bool:
    t = (text or "").lower()
    return bool(_YES.search(t)) and not _NO.search(t)


def _lock_type(db: Session, ctx: ToolContext | None, wanted: str, changed_mind: bool = False) -> None:
    """Counselling vs demo is fixed for the conversation once chosen; switching needs the caller's explicit request."""
    conv = db.get(Conversation, ctx.conversation_id) if ctx else None
    if conv is None:
        return
    if conv.booking_type and conv.booking_type != wanted and not changed_mind:
        other = "a counselling session" if conv.booking_type == "counselling" else "a demo class"
        raise ToolError(f"The caller asked for {other} earlier, not {wanted}. Keep {conv.booking_type}. Only if the caller "
                        f"explicitly said they want to switch, call again with caller_changed_mind=true")
    conv.booking_type = wanted
    db.commit()


def get_slots(db: Session, inp: SlotsIn, ctx: ToolContext | None = None) -> dict:
    _lock_type(db, ctx, inp.type, inp.caller_changed_mind)
    d = _parse_date(inp.date)
    if d < date.today():
        raise ToolError("That date is in the past; ask for a date from today onwards")
    if inp.type == "counselling":
        staff = find_staff(db, inp.person)
        if not staff:
            names = ", ".join(s.name for s in db.scalars(select(Staff)).all())
            raise ToolError(f"No counsellor named '{inp.person}'. Counsellors: {names}")
        slots = _slots_counselling(db, staff, d)
        return {"type": "counselling", "person": staff.name, "date": d.isoformat(),
                "free_slots": [t.strftime("%H:%M") for t in slots[:8]]}
    slots = _slots_demo(db, d)
    return {"type": "demo", "person": "Demo class", "date": d.isoformat(),
            "free_slots": [t.strftime("%H:%M") for t in slots]}


def book_slot(db: Session, inp: BookIn, ctx: ToolContext) -> dict:
    inp.student_name = names.person(inp.student_name) or inp.student_name
    d, t = _parse_date(inp.date), _parse_time(inp.time)
    to = _norm_phone(inp.confirm_to or inp.phone or ctx.caller_phone)
    if not to:
        raise ToolError("No contact number yet. Ask the caller for the WhatsApp number for the confirmation, then book")
    if inp.idempotency_key:
        existing = db.scalar(select(Appointment).where(Appointment.idempotency_key == inp.idempotency_key))
        if existing:
            return {"booking_id": existing.id, "status": "already_confirmed"}
    course = find_course(db, inp.course)
    # the same person already holds this exact slot (booked earlier, maybe for another course): update it, don't duplicate
    dup = db.scalar(select(Appointment).where(Appointment.phone == to, Appointment.date == d, Appointment.time == t,
                                               Appointment.type == inp.type, Appointment.status == "confirmed"))
    if dup:
        if course and dup.course_id != course.id:
            dup.course_id = course.id
            db.commit()
            return {"booking_id": dup.id, "status": "updated", "say": f"Tell them their {inp.type} on that slot is now for {course.name}."}
        return {"booking_id": dup.id, "status": "already_confirmed",
                "say": "Tell them this slot was already booked for them earlier; it stands."}
    staff = None
    if inp.type == "counselling":
        staff = find_staff(db, inp.person)
        if not staff:
            raise ToolError(f"No counsellor named '{inp.person}'")
        if t not in _slots_counselling(db, staff, d):
            raise ToolError(f"{_fmt_time(t)} on {_fmt_date(d)} is no longer free with {staff.name}. Offer another slot")
    else:
        if t not in _slots_demo(db, d):
            raise ToolError(f"No demo class at {_fmt_time(t)} on {_fmt_date(d)}. Offer the listed times")

    # Two-step confirmation: first call reads back, second call (after the caller's "yes") books.
    conv = db.get(Conversation, ctx.conversation_id)
    if conv is not None:
        _lock_type(db, ctx, inp.type)
        what0 = f"counselling session with {staff.name}" if staff else "free demo class"
        course0 = course.name if course else inp.course
        sig = json.dumps([inp.type, staff.id if staff else None, d.isoformat(), t.strftime("%H:%M"),
                          inp.student_name.strip().lower(), course.id if course else inp.course.lower(), to])
        summary = (f"{what0.capitalize()} for {inp.student_name.strip()}, {course0}, on {_fmt_date(d)} at {_fmt_time(t)}. "
                   f"Confirmation will go to WhatsApp {to}.")
        pending = json.loads(conv.pending_booking) if conv.pending_booking else None
        if not inp.confirmed or not pending or pending.get("sig") != sig:
            last_id = db.scalar(select(Message.id).where(Message.conversation_id == conv.id).order_by(Message.id.desc())) or 0
            conv.pending_booking = json.dumps({"sig": sig, "after_message": last_id})
            db.commit()
            changed = " (details changed since the last read-back)" if inp.confirmed and pending else ""
            return {"status": "needs_confirmation", "summary": summary,
                    "instruction": "NOT booked yet" + changed + ". Read this summary to the caller and ask 'Shall I confirm?'. "
                                   "Only after they say yes, call book_slot again with exactly the same details and confirmed=true."}
        if ctx.transcript_in_db:  # our agent recorded what the caller said; check their reply
            reply = db.scalar(select(Message).where(Message.conversation_id == conv.id, Message.role == "user",
                                                    Message.id > pending["after_message"]).order_by(Message.id.desc()))
            if reply is None:
                raise ToolError("Not booked: the caller has not answered the read-back yet. Ask 'Shall I confirm?' and wait for their reply")
            if not is_clear_yes(reply.content):
                raise ToolError(f"Not booked: the caller's reply ('{reply.content[:80]}') is not a clear yes. "
                                "Ask again, or change the details if they asked for a change")

    appt = Appointment(
        type=inp.type, staff_id=staff.id if staff else None, date=d, time=t,
        student_name=inp.student_name.strip(), phone=to, course_id=course.id if course else None,
        for_whom=inp.for_whom or "self", confirm_to=to,
        source="bot_call" if ctx.channel == "call" else "bot_chat",
        idempotency_key=inp.idempotency_key,
    )
    db.add(appt)
    db.add(Lead(name=inp.student_name, phone=to, course_id=course.id if course else None, source=appt.source, note="booked"))
    db.flush()

    what = f"Counselling with {staff.name}" if staff else "Demo class"
    course_name = course.name if course else inp.course
    lms.queue(db, name=inp.student_name, phone=to, channel=_channel_code(ctx), kind="booking",
              note=f"{what} on {_fmt_date(d)} at {_fmt_time(t)}", course_name=course_name,
              demo_on=d if not staff else None, priority="High", conversation_id=ctx.conversation_id)
    from . import notify
    try:
        notify.counsellor(db, staff, conversation_id=ctx.conversation_id, channel=_channel_code(ctx),
                          student_name=inp.student_name, student_phone=to,
                          asking=f"booked: {what} for {course_name}", when=f"{_fmt_date(d)} at {_fmt_time(t)}")
    except Exception as _e:
        log.warning('consultant alert skipped: %s', _e)
    confirm_text = (f"Hi {inp.student_name.split()[0] if inp.student_name else 'there'}, your {what.lower()} is confirmed.\n\n"
                    f"• *Course:* {course_name}\n• *When:* {_fmt_date(d)} at {_fmt_time(t)}\n• *Where:* {settings.office_address}\n\n"
                    f"We will send a reminder and call you about an hour before. See you there! - Disha, {settings.office_name}")
    try:
        if whatsapp.window_open(db, to):          # they have messaged us recently: a plain message is delivered
            whatsapp.send_text(db, to, confirm_text)
        else:                                      # otherwise only an approved template gets through
            whatsapp.send_template(db, to, settings.wa_template_confirm,
                                   [inp.student_name, what, course_name, f"{_fmt_date(d)} {_fmt_time(t)}", settings.office_address])
    except Exception as e:  # booking stands even if the send fails; the log shows it
        log.warning("booking %s: WhatsApp confirmation to %s failed: %s", appt.id, to, e)
        db.add(MessageLog(channel="whatsapp", to=to, kind="template:confirm", payload=str(e), status="failed"))
        try:                                       # last resort: a plain message (delivered if a window happens to be open)
            whatsapp.send_text(db, to, confirm_text)
        except Exception:
            pass
    if conv is not None:
        conv.pending_booking, conv.booking_type = None, None  # ready for a different booking later
    db.commit()
    return {"booking_id": appt.id, "status": "confirmed", "what": what, "course": course_name,
            "when": f"{_fmt_date(d)} {_fmt_time(t)}", "confirmation_sent_to": to,
            "reminder": f"{settings.reminder_minutes_before} minutes before",
            "say": (f"Tell them: the {what} for {course_name} is confirmed for {_fmt_date(d)} at {_fmt_time(t)}; a WhatsApp "
                    f"confirmation is on its way, and about an hour before it we will send a WhatsApp reminder and call them. "
                    f"Do not offer another demo class or a call back.")}


def send_brochure(db: Session, inp: BrochureIn, ctx: ToolContext) -> dict:
    """WhatsApp: the PDF is sent as a document (needs PUBLIC_BASE_URL so Meta can download it).
    Web chat: the download link is returned for Disha to put in her reply; a WhatsApp copy is sent too when a number is known."""
    course = find_course(db, inp.course_id)
    if not course:
        raise ToolError(f"Unknown course '{inp.course_id}'")
    if not course.brochure_url:
        raise ToolError(f"No brochure file is on record for {course.name}; offer to have our consultant send it")
    from . import public_url
    link = public_url.absolute(course.brochure_url)
    public = link.startswith("http")
    phone = inp.phone or ctx.caller_phone
    to = _norm_phone(phone) if phone else None
    on_whatsapp = ctx.conversation_id.startswith("wa:")
    if not to and (on_whatsapp or ctx.channel == "call"):
        raise ToolError("Ask for the WhatsApp number to send the brochure to")
    sent_wa = False
    if to and settings.wa_token:
        if not public:
            if on_whatsapp or ctx.channel == "call":
                raise ToolError("Brochures cannot be sent right now (PUBLIC_BASE_URL is not set on the server). "
                                "Apologise and offer to have our consultant send it")
        else:
            first = (ctx.caller_name or "").split()[0] if ctx.caller_name else ""
            hello = f"Hi {first}, " if first else "Hi, "
            try:
                if not on_whatsapp or to != _norm_phone(ctx.caller_phone or ""):
                    # from a call / the website / to a friend's number. Meta accepts a plain message to anyone but
                    # only delivers it if they wrote to us in the last 24 h; otherwise go straight to the template
                    if not whatsapp.window_open(db, to):
                        raise whatsapp.WindowClosed("this number has not messaged us in the last 24 hours")
                    # greet first, then the file
                    whatsapp.send_text(db, to, hello + f"this is Disha from {settings.office_name}. "
                                       f"As requested, here is the {course.name} brochure. "
                                       f"Reply here or call {settings.consultant_phone or settings.office_phone} for anything else.")
                whatsapp.send_document(db, to, link, f"{course.name} - DhishaAI.pdf", f"{course.name} brochure")
                sent_wa = True
            except whatsapp.WindowClosed:
                # they have never written to our WhatsApp (phone callers): only an approved template may open the chat
                try:
                    whatsapp.send_template_document(db, to, settings.wa_template_brochure, [first or "there", course.name],
                                                    link, f"{course.name} - DhishaAI.pdf")
                    sent_wa = True
                except Exception as e:
                    log.warning("brochure template to %s failed: %s", to, e)
                    raise ToolError(f"WhatsApp will not deliver to {to} until they message us first ({str(e)[:50]}). Tell them: "
                                    f"send 'Hi' to our WhatsApp number {settings.office_phone} and the brochure will come right away")
            except Exception as e:
                if on_whatsapp or ctx.channel == "call":
                    raise ToolError(f"The WhatsApp send failed ({str(e)[:60]}); offer to have our consultant send it")
    db.add(Lead(name=ctx.caller_name or "", phone=to or "", course_id=course.id,
                source="bot_call" if ctx.channel == "call" else "bot_chat", note="brochure"))
    lms.queue(db, name=ctx.caller_name, phone=to, channel=_channel_code(ctx), kind="brochure",
              note="brochure sent on WhatsApp" if sent_wa else "brochure link given in chat",
              course_name=course.name, conversation_id=ctx.conversation_id)
    db.commit()
    from . import notify
    try:
        notify.counsellor(db, None, conversation_id=ctx.conversation_id, channel=_channel_code(ctx),
                          student_name=ctx.caller_name, student_phone=to or ctx.caller_phone,
                          asking=f"asked for the {course.name} brochure")
    except Exception as _e:
        log.warning('consultant alert skipped: %s', _e)
    out = {"file": f"{course.name} brochure", "sent_on_whatsapp": sent_wa, "to": to}
    if sent_wa and on_whatsapp and to == (ctx.caller_phone or to):
        out["say"] = (f"The {course.name} brochure is just above in this chat. Say only: 'Here is the {course.name} brochure.' "
                      f"Do NOT mention any phone number. Then ask if they'd like a free demo class.")
    elif sent_wa:
        out["say"] = f"Tell them the {course.name} brochure has been sent to {to} on WhatsApp."
    if not on_whatsapp and ctx.channel != "call":     # website chat: the link goes in the reply
        out["link"] = link
        out["say"] = (out.get("say", "") + f" Give this download link in the reply: {link}").strip()
    return out


def my_bookings(db: Session, ctx: ToolContext, phone: str | None = None, name: str | None = None) -> dict:
    """Upcoming demo classes / counselling sessions booked for this caller (by phone, else by name)."""
    from .db import Appointment, Course
    try:
        to = _norm_phone(phone or ctx.caller_phone or "")
    except ToolError:
        to = ""
    today = date.today()
    q = db.query(Appointment).filter(Appointment.date >= today, Appointment.status != "cancelled")
    rows = []
    if to:
        rows = q.filter((Appointment.phone == to) | (Appointment.confirm_to == to)).order_by(Appointment.date, Appointment.time).all()
    if not rows and (name or ctx.caller_name):
        n = (name or ctx.caller_name or "").strip().split()[0].lower()
        rows = [a for a in q.order_by(Appointment.date, Appointment.time).all() if (a.student_name or "").lower().startswith(n)]
    out = []
    for a in rows:
        c = db.get(Course, a.course_id) if a.course_id else None
        out.append({"what": "Demo class" if a.type == "demo" else "Counselling session", "course": c.name if c else "",
                    "for": a.student_name, "when": f"{_fmt_date(a.date)} at {_fmt_time(a.time)}", "booking_id": a.id})
    if not out:
        return {"bookings": [], "say": "Tell them you do not see any upcoming booking under their number or name, and offer to book a free demo class."}
    return {"bookings": out, "say": "Read out each booking: what, course, date and time."}


def get_office_address(db: Session, ctx: ToolContext) -> dict:
    link = f"https://www.google.com/maps/search/?api=1&query={DEST}"
    if ctx.channel == "chat" and ctx.caller_phone:
        try:
            whatsapp.send_location(db, ctx.caller_phone, *OFFICE_LATLNG, settings.office_name, settings.office_address)
            db.commit()
        except Exception:
            pass
    return {"name": settings.office_name, "address": settings.office_address, "landmark": settings.office_landmark,
            "nearest_metro": settings.office_metro, "phone_and_whatsapp": settings.office_phone, "email": settings.office_email,
            "hours": settings.office_hours or "not published on the website; please call before visiting",
            "visits": "Visitors are welcome; a meeting with the team can be booked", "maps_link": link}


# Indicative door-to-door minutes until the Google Routes API is wired in (week 3).
_AREAS = [
    (("majestic", "kempegowda"), "Majestic", 80, 65, 55, True),
    (("indiranagar",), "Indiranagar", 55, 45, 35, True),
    (("mg road", "trinity"), "MG Road", 65, 55, 45, True),
    (("marathahalli", "marathalli"), "Marathahalli", 35, 30, 22, False),
    (("kr puram", "k r puram", "tin factory"), "KR Puram", 35, 30, 22, True),
    (("mahadevapura",), "Mahadevapura", 25, 20, 15, True),
    (("electronic city", "ecity"), "Electronic City", 85, 70, 55, False),
    (("silk board", "hsr", "btm"), "Silk Board / HSR", 70, 60, 45, False),
    (("koramangala",), "Koramangala", 70, 55, 45, False),
    (("hebbal", "yelahanka", "manyata"), "Hebbal / Yelahanka", 80, 65, 55, False),
    (("sarjapur", "bellandur"), "Sarjapur / Bellandur", 50, 40, 30, False),
    (("hoskote", "kadugodi", "hope farm"), "Hoskote / Kadugodi", 20, 15, 12, True),
    (("jayanagar", "jp nagar", "banashankari"), "South Bengaluru", 85, 70, 55, False),
]


def send_directions(db: Session, inp: DirectionsIn, ctx: ToolContext) -> dict:
    """WhatsApp the caller directions to the office: a greeting, the address, the route and the Google Maps link,
    plus a location pin. Used when they ask to 'send the map / directions to my number'."""
    d = get_directions(db, inp)
    phone = inp.phone or ctx.caller_phone
    to = _norm_phone(phone) if phone else None
    if not to:
        raise ToolError("Ask for the WhatsApp number to send the directions to")
    if not settings.wa_token:
        raise ToolError("WhatsApp sending is not configured on this server; give the directions in words instead")
    first = (ctx.caller_name or "").split()[0] if ctx.caller_name else ""
    text = (f"Hi {first or 'there'}, this is Disha from {settings.office_name}.\n\n"
            f"Directions to our office from {d['origin']} ({inp.mode}):\n{d['suggested_route']}\n"
            f"Approx. {d['estimated_minutes']} minutes.\n\n"
            f"Address: {settings.office_address}\nLandmark: {settings.office_landmark}\n\n"
            f"Google Maps: {d['maps_link']}")
    try:
        if not (ctx.conversation_id.startswith("wa:") and to == _norm_phone(ctx.caller_phone or "")) \
                and not whatsapp.window_open(db, to):
            raise whatsapp.WindowClosed("this number has not messaged us in the last 24 hours")
        whatsapp.send_text(db, to, text)
        try:
            whatsapp.send_location(db, to, *OFFICE_LATLNG, settings.office_name, settings.office_address)
        except Exception:
            pass
    except whatsapp.WindowClosed:
        try:
            whatsapp.send_template(db, to, settings.wa_template_directions,
                                   [first or "there", d["origin"], d["suggested_route"][:300], d["maps_link"]])
        except Exception as e:
            raise ToolError(f"WhatsApp will not deliver to {to} until they message us first ({str(e)[:50]}). Tell them: "
                            f"send 'Hi' to our WhatsApp number {settings.office_phone} and the directions will come right away")
    except whatsapp.RateLimited as e:
        raise ToolError(f"WhatsApp is temporarily refusing messages to this number ({str(e)[:60]}); give the directions in words")
    db.commit()
    return {"sent_on_whatsapp": True, "to": to, "maps_link": d["maps_link"],
            "say": f"Tell them the directions and the Google Maps link have been sent to {to} on WhatsApp."}


def get_directions(db: Session, inp: DirectionsIn) -> dict:
    n = inp.origin.lower()
    area = next((a for a in _AREAS if any(k in n for k in a[0])), None)
    name, bus, car, bike, metro = (area[1:] if area else (inp.origin, 60, 50, 40, False))
    mins = {"bus": bus, "car": car, "bike": bike}[inp.mode]
    tm = {"bus": "transit", "bike": "two-wheeler", "car": "driving"}[inp.mode]
    link = f"https://www.google.com/maps/dir/?api=1&origin={quote(inp.origin)}&destination={DEST}&travelmode={tm}"
    leave_by = None
    if inp.arrive_by:
        try:
            arr = datetime.combine(date.today(), _parse_time(inp.arrive_by)) - timedelta(minutes=mins + 10)
            leave_by = _fmt_time(arr.time())
        except ToolError:
            pass
    if inp.mode == "bus":
        route = ("Namma Metro Purple Line to Hopefarm Channasandra, then a 10-minute walk or auto to Arya Hub Mall."
                 if metro else
                 "BMTC bus towards Whitefield / Kadugodi via Marathahalli; get down at Hope Farm junction. Or reach the nearest Purple Line station and take the metro to Hopefarm Channasandra.")
    elif inp.mode == "bike":
        route = "Whitefield Main Road to Hope Farm junction; two-wheeler parking in the mall basement."
    else:
        route = "Via Marathahalli - Whitefield Main Road or ITPL Main Road to Hope Farm junction; car parking in the basement. Add 15 minutes in peak hours."
    return {"origin": inp.origin, "area": name, "mode": inp.mode, "estimated_minutes": mins,
            "suggested_route": route, "leave_by": leave_by or "n/a", "maps_link": link,
            "note": "Indicative; live timing in the Google Maps link"}


_WANTS_CALLBACK = re.compile(r"\b(call ?back|call me|schedule|later|tomorrow|evening|morning|afternoon|tonight|"
                             r"at \d|o'?clock|\d\s*(am|pm)|not now)\b", re.I)


def _asked_for_callback(db: Session, conversation_id: str) -> bool:
    """True when the caller's latest message asks for a call back / a time, not to be connected right now."""
    last = db.scalars(select(Message).where(Message.conversation_id == conversation_id, Message.role == "user")
                      .order_by(Message.id.desc()).limit(1)).first()
    return bool(last and _WANTS_CALLBACK.search(last.content or ""))


def handoff(db: Session, inp: HandoffIn, ctx: ToolContext) -> dict:
    staff = find_staff(db, inp.staff_name)
    if not staff:
        raise ToolError(f"No counsellor named '{inp.staff_name}'")
    if _asked_for_callback(db, ctx.conversation_id):
        raise ToolError(f"The caller asked to be called back / gave a time, so do not connect them now. Ask for (or confirm) "
                        f"the day and time and call create_callback with staff_name='{staff.name}' instead.")
    if ctx.channel != "call":
        # Website / WhatsApp chats are never transferred: tell the person the counsellor's number and whether they
        # are free right now, and offer a callback. (Phone calls are transferred below.)
        state = {"online": "free right now", "busy": "busy right now"}.get(staff.status, "not in the office right now")
        phone = staff.phone or settings.office_phone
        from . import notify
        try:
            notify.counsellor(db, staff, conversation_id=ctx.conversation_id, channel=_channel_code(ctx),
                              student_name=ctx.caller_name, student_phone=ctx.caller_phone, asking=inp.summary)
        except Exception as _e:
            log.warning('consultant alert skipped: %s', _e)
        who = settings.consultant_name if settings.consultant_phone else staff.name
        others = [] if settings.consultant_phone else \
                 [f"{s.name} ({s.phone})" for s in _active_staff(db) if s.status == "online" and s.id != staff.id and s.phone]
        say = f"{who[0].upper() + who[1:]} is {state}. You can call or WhatsApp {who} on {phone} to clarify your query."
        if staff.status != "online" and others:
            say += " Free right now: " + ", ".join(others[:2]) + "."
        say += f" Or I can schedule a call back with {who}: just tell me a day and time."
        return {"transferred": False, "counsellor": who, "status": staff.status, "phone": phone,
                "others_online": others, "say": say}
    if staff.status != "online":
        online = ", ".join(s.name for s in db.scalars(select(Staff).where(Staff.status == "online")).all()) or "nobody"
        raise ToolError(f"{staff.name} is {staff.status} right now. Online: {online}. Offer create_callback instead")
    h = Handoff(conversation_id=ctx.conversation_id, staff_id=staff.id, channel=ctx.channel, summary=inp.summary)
    db.add(h)
    conv = db.get(Conversation, ctx.conversation_id)
    if conv:
        conv.muted = True
    from . import notify   # the counsellor sees who is being transferred to them before the phone rings
    try:
        notify.counsellor(db, staff, conversation_id=ctx.conversation_id, channel="call",
                          student_name=ctx.caller_name, student_phone=ctx.caller_phone, asking=inp.summary)
    except Exception as _e:
        log.warning('consultant alert skipped: %s', _e)
    lms.queue(db, name=ctx.caller_name, phone=ctx.caller_phone, channel=_channel_code(ctx), kind="handoff",
              note=f"to {staff.name}: {inp.summary}", priority="High", conversation_id=ctx.conversation_id)
    db.commit()
    # phone call: the voice worker reads transfer_to and dials it
    return {"transferred_to": staff.name, "transfer_to": staff.phone, "whisper": inp.summary[:120], "status": "connected"}


def create_callback(db: Session, inp: CallbackIn, ctx: ToolContext) -> dict:
    if inp.name:
        inp.name = names.person(inp.name)
    to = _norm_phone(inp.phone or ctx.caller_phone)
    if not to:
        raise ToolError("Ask for the number to call back on")
    from . import callbacks
    when = None
    if inp.callback_date or inp.callback_time:
        if not (inp.callback_date and inp.callback_time):
            raise ToolError("Ask the caller for both the day and the time for the callback")
        when = datetime.combine(_parse_date(inp.callback_date), _parse_time(inp.callback_time))
        start, end = callbacks.call_window()
        if when < datetime.now() + timedelta(minutes=2):
            raise ToolError(f"That time has already passed. We call between {callbacks.call_window_text()}; ask for a later "
                            f"time today if still inside that window, otherwise tomorrow")
        if not (start <= when.time() <= end):
            raise ToolError(f"We only call between {callbacks.call_window_text()}; ask for a time in that window")
        # one pending call back per number: a new request replaces the earlier one still waiting
        olds = db.query(Callback).filter(Callback.phone == to, Callback.status.in_(("scheduled", "manual")),
                                         Callback.kind != "reminder").all()
        gap = timedelta(minutes=max(5, settings.callback_gap_minutes))
        own_slot = any(o.callback_at and abs(o.callback_at - when) < gap for o in olds)   # the clash is their own old call
        if not own_slot and not callbacks.is_free(when):
            alt = ", ".join(t.strftime("%I:%M %p").lstrip("0") + ("" if t.date() == when.date() else t.strftime(" on %a %d %b"))
                            for t in callbacks.free_times(when))
            raise ToolError(f"Our consultant already has a call around {when.strftime('%I:%M %p').lstrip('0')}. "
                            f"Free times: {alt}. Ask the caller to pick one, then call create_callback again")
    elif settings.auto_callback_calls:
        raise ToolError("Ask the caller what day and time would be best for us to call them back, then call "
                        "create_callback again with callback_date and callback_time")
    label = callbacks.describe(when) if when else (inp.preferred_time or "any time")
    auto = bool(when) and callbacks.outbound_ready()
    wanted = find_staff(db, inp.staff_name) if inp.staff_name else None
    for old_cb in db.query(Callback).filter(Callback.phone == to, Callback.status.in_(("scheduled", "manual")),
                                            Callback.kind != "reminder").all():
        old_cb.status, old_cb.last_error = "replaced", "caller asked for a new call back"
    h = Callback(name=inp.name or ctx.caller_name or "", phone=to, channel=_channel_code(ctx),
                 conversation_id=ctx.conversation_id, counsellor_id=wanted.id if wanted else None,
                 counsellor_name=wanted.name if wanted else "", reason=inp.reason or "",
                 callback_at=when, callback_label=label[:60], status="scheduled" if auto else "manual")
    db.add(h)
    db.add(Lead(name=inp.name or ctx.caller_name or "", phone=to, source="bot_call" if ctx.channel == "call" else "bot_chat", note=f"callback: {inp.reason}"))
    lms.queue(db, name=inp.name or ctx.caller_name, phone=to, channel=_channel_code(ctx), kind="callback",
              note=inp.reason, callback_time=label, priority="High", conversation_id=ctx.conversation_id)
    db.commit()
    from . import notify   # the consultant gets the request with Yes / No buttons; her answer reaches the student
    if settings.consultant_phone:
        try:
            notify.callback_request(db, h)
        except Exception as _e:
            log.warning('consultant alert skipped: %s', _e)
    else:
        targets = [wanted] if wanted else notify.online_counsellors(db)
        for s_ in targets[:3]:
            try:
                notify.counsellor(db, s_, conversation_id=ctx.conversation_id, channel=_channel_code(ctx),
                                  student_name=inp.name or ctx.caller_name, student_phone=to,
                                  asking=f"wants a call back: {inp.reason}", when=label)
            except Exception as _e:
                log.warning('consultant alert skipped: %s', _e)
    who = f" to talk to {settings.consultant_name if settings.consultant_phone else wanted.name}" if wanted else ""
    return {"task_id": h.id, "status": "scheduled" if auto else "queued", "callback": label, "number": to,
            "counsellor": wanted.name if wanted else None,
            "say": f"Confirm to the caller: we will call {to} {label}{who}."}
