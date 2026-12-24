"""Callbacks Disha places herself, at the time the caller asked for.

Every callback request becomes a row in the `callbacks` table (who asked, when, number, counsellor, time to call,
status). Every minute the scheduler calls place_due(): each due row is dialled through LiveKit (same path as
POST /phone/call) from the active line's number. On the call Disha says "you had scheduled a call back to talk to
<counsellor>" and transfers to that counsellor; if the counsellor does not pick up the row is retried.

Status: scheduled -> calling -> done | no_answer | counsellor_missed | failed. manual = outbound calling is off
(AUTO_CALLBACK_CALLS=false or no trunk), the row is a task for the team. GET /console/callbacks lists them.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, time as dtime, timedelta

from sqlalchemy import select

from .config import settings
from .db import Callback, SessionLocal

log = logging.getLogger(__name__)

# The API's own event loop (set at startup). The scheduler runs in a thread, where asyncio.run() breaks the
# LiveKit client ("cannot schedule new futures after shutdown"), so dials are handed to this loop instead.
MAIN_LOOP: asyncio.AbstractEventLoop | None = None


def _run(coro, timeout: float = 20):
    if MAIN_LOOP and MAIN_LOOP.is_running():
        return asyncio.run_coroutine_threadsafe(coro, MAIN_LOOP).result(timeout=timeout + 5)
    return asyncio.run(asyncio.wait_for(coro, timeout=timeout))


def call_window() -> tuple[dtime, dtime]:
    """CALLBACK_CALL_HOURS "09:00-20:00" -> (09:00, 20:00). Calls are only placed inside this window.
    "24:00" (or "00:00" as the end) means until midnight."""
    try:
        a, b = (x.strip() for x in settings.callback_call_hours.split("-"))
        start = dtime.fromisoformat(a)
        end = dtime(23, 59, 59) if b in ("24:00", "24", "00:00", "0:00") else dtime.fromisoformat(b)
        return start, end
    except Exception:
        log.warning("CALLBACK_CALL_HOURS=%r is not HH:MM-HH:MM; using 09:00-20:00", settings.callback_call_hours)
        return dtime(9, 0), dtime(20, 0)


def call_window_text() -> str:
    """'9 AM and 8 PM' / '9 AM and midnight', for what Disha says."""
    start, end = call_window()
    def fmt(t: dtime) -> str:
        if t >= dtime(23, 59):
            return "midnight"
        return t.strftime("%I:%M %p").lstrip("0").replace(":00", "")
    return f"{fmt(start)} and {fmt(end)}"


def outbound_ready() -> bool:
    from . import phone_line
    return bool(settings.auto_callback_calls and settings.livekit_url and settings.livekit_api_key
                and settings.livekit_api_secret and settings.livekit_sip_trunk_id and phone_line.active()["number"])


def free_times(when: datetime, n: int = 3) -> list[datetime]:
    """The next free call-back times at or after `when`, on a CALLBACK_GAP_MINUTES grid, inside the call window."""
    gap = max(5, settings.callback_gap_minutes)
    start, end = call_window()
    db = SessionLocal()
    try:
        busy = [c.callback_at for c in db.scalars(select(Callback).where(Callback.status.in_(("scheduled", "calling", "manual")),
                                                                          Callback.kind != "reminder",
                                                                          Callback.callback_at >= when - timedelta(minutes=gap),
                                                                          Callback.callback_at <= when + timedelta(days=2))).all()]
    finally:
        db.close()
    t = when.replace(second=0, microsecond=0)
    t += timedelta(minutes=(-t.minute) % gap)
    out = []
    for _ in range(300):
        if len(out) >= n:
            break
        if start <= t.time() <= end and t > datetime.now() and not any(abs((b - t).total_seconds()) < gap * 60 for b in busy):
            out.append(t)
        t += timedelta(minutes=gap)
        if t.time() > end:                      # next day's window
            t = datetime.combine(t.date() + timedelta(days=1), start)
    return out


def is_free(when: datetime, exclude_id: int | None = None) -> bool:
    gap = max(5, settings.callback_gap_minutes)
    db = SessionLocal()
    try:
        q = select(Callback).where(Callback.status.in_(("scheduled", "calling", "manual")), Callback.kind != "reminder",
                                   Callback.callback_at > when - timedelta(minutes=gap),
                                   Callback.callback_at < when + timedelta(minutes=gap))
        if exclude_id:
            q = q.where(Callback.id != exclude_id)
        return db.scalars(q).first() is None
    finally:
        db.close()


def place_due() -> None:
    """Scheduler job (every minute): dial every scheduled callback whose time has come."""
    if not outbound_ready():
        return
    start, end = call_window()
    now = datetime.now()
    if not (start <= now.time() <= end):
        return
    db = SessionLocal()
    try:
        due = db.scalars(select(Callback).where(Callback.status == "scheduled", Callback.callback_at <= now)
                         .order_by(Callback.callback_at)).all()
        for cb in due[:3]:            # a few per minute keeps within OUTBOUND_CALLS_PER_HOUR
            if not cb.phone:
                cb.status, cb.last_error = "failed", "no phone number"
                db.commit()
                continue
            cb.status = "calling"
            cb.attempts = (cb.attempts or 0) + 1
            db.commit()
            try:
                cb.room = _dial(cb, db)
                cb.last_error = ""
                log.info("callback %s: calling %s (attempt %s)", cb.id, cb.phone, cb.attempts)
            except Exception as e:
                log.warning("callback %s: could not place the call: %s", cb.id, e)
                _retry_or_give_up(cb, f"dial failed: {e}")
            db.commit()
    finally:
        db.close()


def _counsellor_for(db, cb: Callback):
    """Who the callback connects to: the counsellor the student asked for, else whoever is online now."""
    from .db import Staff
    if settings.consultant_phone:
        s = db.scalars(select(Staff).where(Staff.name == "Consultant")).first()
        if s and s.phone:
            return s
    if cb.counsellor_id:
        s = db.get(Staff, cb.counsellor_id)
        if s and s.phone:
            return s
    for status in ("online", "busy"):
        s = db.scalars(select(Staff).where(Staff.status == status, Staff.phone != "")).first()
        if s:
            return s
    return None


def _dial(cb: Callback, db) -> str:
    from . import phone_line
    from .routers.phone import _place_call
    line = phone_line.active()
    reason = cb.reason or ""
    spoken_reason = "the callback you asked for" + (f", about {reason}" if reason and len(reason) < 80 else "")
    room = f"call-out-{int(time.time())}-cb{cb.id}"
    meta = {"direction": "outbound", "name": cb.name or "", "reason": spoken_reason, "phone": cb.phone,
            "line": line["provider"], "callback_id": cb.id}
    c = None if cb.kind == "reminder" else _counsellor_for(db, cb)
    if c:   # Disha opens the call, then connects the student to this counsellor
        meta.update(counsellor=settings.consultant_name if settings.consultant_phone else c.name,
                    counsellor_phone=phone_line.e164(c.phone))
    _run(_place_call(room, phone_line.e164(cb.phone), line["number"], meta))
    return room


def _retry_or_give_up(cb: Callback, why: str, retry_minutes: int | None = None) -> None:
    cb.last_error = why[:300]
    if cb.kind == "reminder":           # one more try after 10 minutes, then leave it (the WhatsApp reminder went out)
        if (cb.attempts or 0) < 2:
            cb.status, cb.callback_at = "scheduled", datetime.now() + timedelta(minutes=10)
        else:
            cb.status = "no_answer" if "answer" in why else "failed"
        return
    if (cb.attempts or 0) < settings.callback_max_attempts:
        cb.status = "scheduled"
        cb.callback_at = datetime.now() + timedelta(minutes=retry_minutes or settings.callback_retry_minutes)
    elif "counsellor" in why:
        cb.status = "counsellor_missed"
    else:
        cb.status = "no_answer" if "answer" in why else "failed"


def counsellor_missed(callback_id: int) -> None:
    """The student answered but the counsellor did not pick up: call the student again a little later."""
    db = SessionLocal()
    try:
        cb = db.get(Callback, int(callback_id))
        if not cb:
            return
        _retry_or_give_up(cb, "counsellor did not answer", retry_minutes=min(settings.callback_retry_minutes, 15))
        db.commit()
        log.info("callback %s: counsellor did not answer -> %s", cb.id, cb.status)
    finally:
        db.close()


def schedule_reminder_call(db, *, name: str, phone: str, what: str, course: str, start: datetime, channel: str = "wa") -> Callback:
    """A reminder call Disha places herself about an hour before a demo class / counselling session: she says when
    and where it is and answers questions; nobody is connected."""
    about = f" for {course}" if course else ""
    reason = (f"reminder: your free {what}{about} is {describe(start)} at our office in Whitefield"
              if what == "demo class" else f"reminder: your {what} with our consultant is {describe(start)}")
    cb = Callback(name=name or "", phone=phone, channel=channel, reason=reason, kind="reminder",
                  callback_at=datetime.now(), callback_label=describe(start), status="scheduled" if outbound_ready() else "manual")
    db.add(cb)
    return cb


def report(callback_id: int, answered: bool) -> None:
    """Called by the voice worker when a callback call was answered or not."""
    db = SessionLocal()
    try:
        cb = db.get(Callback, int(callback_id))
        if not cb:
            return
        if answered:
            cb.status = "done"
        else:
            _retry_or_give_up(cb, "no answer")
        db.commit()
        log.info("callback %s: %s", cb.id, cb.status)
    finally:
        db.close()


def describe(when: datetime) -> str:
    """'today at 4 PM' / 'tomorrow at 11:30 AM' / 'Saturday, 21 November at 4 PM' (how Disha confirms it)."""
    t = when.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")
    d = when.date()
    today = datetime.now().date()
    if d == today:
        day = "today"
    elif d == today + timedelta(days=1):
        day = "tomorrow"
    else:
        day = when.strftime("%A, %d %B").replace(" 0", " ")
    return f"{day} at {t}"


__all__ = ["call_window", "call_window_text", "outbound_ready", "place_due", "report", "counsellor_missed", "describe", "json"]
