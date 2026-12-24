"""Background jobs: reminder before each appointment, and a daily follow-up for leads
who asked for a brochure but never booked. Runs inside the API process (APScheduler);
move to a separate worker if the API scales to more than one instance."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import select

from . import whatsapp
from .config import settings
from .db import Course, Appointment, Lead, SessionLocal

log = logging.getLogger(__name__)
logging.getLogger("apscheduler").setLevel(logging.WARNING)   # the every-minute job lines hide real messages
def _tz():
    from zoneinfo import ZoneInfo
    for name in (settings.tz, "Asia/Kolkata", "UTC"):
        try:
            return ZoneInfo(name)
        except Exception:
            continue
    return None


scheduler = BackgroundScheduler(timezone=_tz())


def send_reminders() -> None:
    """Every 5 minutes: WhatsApp template to anyone whose appointment starts in the next window."""
    db = SessionLocal()
    try:
        now = datetime.now()
        lo, hi = now + timedelta(minutes=settings.reminder_minutes_before - 5), now + timedelta(minutes=settings.reminder_minutes_before + 5)
        rows = db.scalars(select(Appointment).where(
            Appointment.status == "confirmed", Appointment.reminder_sent.is_(False), Appointment.date == lo.date())).all()
        for a in rows:
            start = datetime.combine(a.date, a.time)
            if lo <= start <= hi:
                what = "demo class" if a.type == "demo" else "counselling session"
                course = (db.get(Course, a.course_id).name if a.course_id and db.get(Course, a.course_id) else "")
                when = start.strftime("%I:%M %p").lstrip("0")
                a.reminder_sent = True           # one attempt per appointment, whatever happens below
                try:
                    text = (f"Hi {a.student_name.split()[0] if a.student_name else 'there'}, a reminder from Disha at "
                            f"{settings.office_name}: your {what}{' for ' + course if course else ''} is today at {when}.\n"
                            f"Address: {settings.office_address}\nSee you soon!")
                    if whatsapp.window_open(db, a.confirm_to):
                        whatsapp.send_text(db, a.confirm_to, text)
                    else:
                        whatsapp.send_template(db, a.confirm_to, settings.wa_template_reminder,
                                               [a.student_name, what, when, settings.office_address])
                except Exception:
                    log.exception("WhatsApp reminder failed for appointment %s", a.id)
                try:                             # and Disha calls them about it (see callbacks.schedule_reminder_call)
                    from . import callbacks
                    callbacks.schedule_reminder_call(db, name=a.student_name, phone=a.confirm_to or a.phone, what=what,
                                                     course=course, start=start, channel="wa" if a.source == "bot_chat" else "call")
                except Exception:
                    log.exception("reminder call could not be scheduled for appointment %s", a.id)
        db.commit()
    finally:
        db.close()


def follow_up_leads() -> None:
    """Daily 11:00: nudge leads who got a brochure 2 days ago and have no booking. Respect calling hours."""
    db = SessionLocal()
    try:
        cutoff = datetime.utcnow() - timedelta(days=2)
        leads = db.scalars(select(Lead).where(Lead.note == "brochure", Lead.created_at <= cutoff)).all()
        booked = {a.phone for a in db.scalars(select(Appointment)).all()}
        for l in leads:
            if l.phone in booked:
                continue
            # Business-initiated: must be an approved template outside the 24-hour window.
            try:
                whatsapp.send_template(db, l.phone, "brochure_follow_up", [l.name or "there"])
                l.note = "brochure_followed_up"
            except Exception:
                log.exception("follow-up failed for lead %s", l.id)
        db.commit()
    finally:
        db.close()


def start() -> None:
    from . import wp_sync
    if settings.wp_base_url:
        scheduler.add_job(wp_sync.sync_courses, "interval", minutes=settings.wp_sync_minutes, id="wp_courses", replace_existing=True, next_run_time=datetime.now(_tz()))
    scheduler.add_job(send_reminders, "interval", minutes=5, id="reminders", replace_existing=True)
    from . import warmup
    scheduler.add_job(warmup.tick, "interval", minutes=10, id="answer_warmup", replace_existing=True)
    warmup.start_later(20)
    from . import course_docs
    scheduler.add_job(course_docs.watch, "interval", minutes=1, id="course_catalogue", replace_existing=True)
    from . import callbacks
    scheduler.add_job(callbacks.place_due, "interval", minutes=1, id="callbacks", replace_existing=True, max_instances=1)
    from . import lms
    if lms.enabled():  # anything not yet delivered to the admin portal
        scheduler.add_job(lms.flush, "interval", minutes=1, id="lms_sync", replace_existing=True)
    scheduler.add_job(follow_up_leads, "cron", hour=11, minute=0, id="follow_up", replace_existing=True)
    if settings.website_refresh_enabled:
        from . import site_refresh
        hours = max(1, settings.website_refresh_hours)
        scheduler.add_job(site_refresh.refresh, "interval", hours=hours, id="website_refresh", replace_existing=True)
        last = site_refresh.load().get("refreshed_at")
        stale = not last or (datetime.now() - datetime.fromisoformat(last)).total_seconds() > hours * 3600
        if stale:  # first run, or the server was off: refresh in the background a few seconds after startup
            scheduler.add_job(site_refresh.refresh, "date", run_date=datetime.now(_tz()) + timedelta(seconds=10),
                              id="website_refresh_now", replace_existing=True)
    scheduler.start()
