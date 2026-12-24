"""Database models and session (MySQL). Tables are created on first start; sql/schema.sql has the same DDL."""
from __future__ import annotations

import logging

from datetime import datetime, date, time
from typing import Iterator

from sqlalchemy import (
    Boolean, Date, DateTime, ForeignKey, Integer, String, Text, Time, UniqueConstraint,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .config import settings

_local_test = settings.database_url.startswith("sqlite") and settings.allow_local_test_db
if not settings.database_url.startswith("mysql") and not _local_test:
    raise RuntimeError(
        "DATABASE_URL must be a MySQL address, e.g. "
        "mysql+pymysql://disha:<password>@localhost:3306/disha?charset=utf8mb4 "
        "(create the database with: mysql -u root -p < sql/schema.sql). "
        "To try the app on a laptop without MySQL, set ALLOW_LOCAL_TEST_DB=true and DATABASE_URL=sqlite:///./local-test.db "
        "(a throwaway file; not for real use).")

engine = create_engine(
    settings.database_url,
    **({"connect_args": {"check_same_thread": False}} if _local_test else
       {"pool_pre_ping": True,      # MySQL drops idle connections; check before use instead of failing a request
        "pool_recycle": 1800, "pool_size": 5, "max_overflow": 10}),
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class Course(Base):
    __tablename__ = "courses"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    track: Mapped[str] = mapped_column(String(60), default="")
    fee_inr: Mapped[int] = mapped_column(Integer)
    duration_weeks: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(80))
    next_batch: Mapped[date] = mapped_column(Date)
    suited_for: Mapped[str] = mapped_column(Text)
    brochure_url: Mapped[str] = mapped_column(String(300), default="")
    # fee_inr 0 / mode "" = not published; duration_text and details come from the website (app/knowledge.py)
    duration_text: Mapped[str | None] = mapped_column(String(40), nullable=True)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Staff(Base):
    __tablename__ = "staff"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    role: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(20))
    # right-now presence, set from the console: online | busy | out
    status: Mapped[str] = mapped_column(String(10), default="out")
    takes_bookings: Mapped[bool] = mapped_column(Boolean, default=True)


class WorkingHours(Base):
    """When a counsellor can take counselling bookings (weekday 0=Mon ... 6=Sun)."""
    __tablename__ = "working_hours"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    staff_id: Mapped[int] = mapped_column(ForeignKey("staff.id"))
    weekday: Mapped[int] = mapped_column(Integer)
    start: Mapped[time] = mapped_column(Time)
    end: Mapped[time] = mapped_column(Time)


class DemoSlot(Base):
    """Fixed demo-class times (weekday 0=Mon ... 6=Sun)."""
    __tablename__ = "demo_slots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    weekday: Mapped[int] = mapped_column(Integer)
    start: Mapped[time] = mapped_column(Time)
    capacity: Mapped[int] = mapped_column(Integer, default=10)


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_appt_idem"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(12))  # counselling | demo
    staff_id: Mapped[int | None] = mapped_column(ForeignKey("staff.id"), nullable=True)
    date: Mapped[date] = mapped_column(Date)
    time: Mapped[time] = mapped_column(Time)
    student_name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(20))
    course_id: Mapped[str | None] = mapped_column(ForeignKey("courses.id"), nullable=True)
    for_whom: Mapped[str] = mapped_column(String(120), default="self")
    confirm_to: Mapped[str] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(12))  # bot_chat | bot_call | manual
    status: Mapped[str] = mapped_column(String(12), default="confirmed")
    reminder_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Lead(Base):
    __tablename__ = "leads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(20))
    course_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source: Mapped[str] = mapped_column(String(12))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Callback(Base):
    """Everyone who asked to be called back: who, when they asked, when to call, which counsellor, how it went."""
    __tablename__ = "callbacks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), default="")
    phone: Mapped[str] = mapped_column(String(20))
    channel: Mapped[str] = mapped_column(String(10), default="")        # web | wa | call
    conversation_id: Mapped[str] = mapped_column(String(40), default="")
    counsellor_id: Mapped[int | None] = mapped_column(ForeignKey("staff.id"), nullable=True)
    counsellor_name: Mapped[str] = mapped_column(String(80), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)   # local time (TZ)
    callback_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)   # when they asked to be called
    callback_label: Mapped[str] = mapped_column(String(60), default="")             # "today at 8:55 PM"
    status: Mapped[str] = mapped_column(String(20), default="scheduled")  # scheduled|calling|done|no_answer|counsellor_missed|failed|manual
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(String(300), default="")
    consultant_reply: Mapped[str] = mapped_column(String(10), default="")   # "" (not answered) | yes | no
    kind: Mapped[str] = mapped_column(String(12), default="callback")       # callback (connects to the consultant) | reminder
    room: Mapped[str] = mapped_column(String(80), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class Handoff(Base):
    __tablename__ = "handoffs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(String(40))
    staff_id: Mapped[int | None] = mapped_column(ForeignKey("staff.id"), nullable=True)
    channel: Mapped[str] = mapped_column(String(8))  # chat | call
    summary: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(10), default="handoff")  # handoff | callback
    preferred_time: Mapped[str] = mapped_column(String(60), default="")
    done: Mapped[bool] = mapped_column(Boolean, default=False)
    # callbacks Disha places herself (app/callbacks.py): when, and how it went
    callback_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    call_status: Mapped[str] = mapped_column(String(12), default="")   # scheduled | calling | done | no_answer | failed | manual
    call_attempts: Mapped[int] = mapped_column(Integer, default=0)
    call_room: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Conversation(Base):
    """One per caller phone number. muted = a human owns the thread."""
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # wa:<phone> or call:<id>
    phone: Mapped[str] = mapped_column(String(20))
    channel: Mapped[str] = mapped_column(String(8))
    caller_name: Mapped[str] = mapped_column(String(120), default="")
    muted: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    # Booking guardrails (enforced in tools.book_slot / get_slots, not by the prompt)
    booking_type: Mapped[str | None] = mapped_column(String(12), nullable=True)     # counselling | demo, locked once chosen
    pending_booking: Mapped[str | None] = mapped_column(Text, nullable=True)        # JSON: details read back, awaiting "yes"


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
    role: Mapped[str] = mapped_column(String(10))  # user | assistant | human | tool
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class WaInbox(Base):
    """Every WhatsApp message id we have handled: Meta re-delivers messages (retries, after downtime), and each one
    must be answered once only."""
    __tablename__ = "wa_inbox"
    message_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class MessageLog(Base):
    """Outbound sends: WhatsApp templates, documents, emails, reminders."""
    __tablename__ = "message_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    channel: Mapped[str] = mapped_column(String(10))  # whatsapp | email | call
    to: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(30))
    payload: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="sent")
    wamid: Mapped[str] = mapped_column(String(120), default="")     # Meta's message id, matched to status webhooks
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class LmsSync(Base):
    """Outbox for the DhishaAI Admin Portal (app/lms.py): one row per lead/booking/callback to send, with retries."""
    __tablename__ = "lms_sync"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(12))        # enquiry | booking | brochure | callback | handoff
    phone: Mapped[str] = mapped_column(String(12))
    payload: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="pending")   # pending | done | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(String(300), default="")
    lms_enquiry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


def init_db() -> None:
    Base.metadata.create_all(engine)
    _add_missing_columns()
    _ensure_consultant()
    _unmute_chats()


def _unmute_chats() -> None:
    """Chats are never handed over to a person any more; clear any mute left from the old counsellor inbox."""
    db = SessionLocal()
    try:
        n = db.query(Conversation).filter(Conversation.muted.is_(True), Conversation.channel != "call") \
              .update({Conversation.muted: False}, synchronize_session=False)
        db.query(Handoff).filter(Handoff.kind != "callback", Handoff.done.is_(False)) \
          .update({Handoff.done: True}, synchronize_session=False)
        db.commit()
        if n:
            logging.getLogger(__name__).info("unmuted %s chat conversation(s) left over from the counsellor inbox", n)
    finally:
        db.close()


def _ensure_consultant() -> None:
    """CONSULTANT_PHONE set: the staff table holds exactly one row, 'Consultant', with that number and no role.
    Older named counsellors are removed; their bookings/callbacks are re-pointed at the consultant."""
    from .config import settings
    from datetime import time as dtime
    if not settings.consultant_phone:
        return
    db = SessionLocal()
    try:
        rows = db.query(Staff).all()
        me = next((s for s in rows if s.name == "Consultant"), None)
        if me is None:
            me = Staff(name="Consultant", role="", phone=settings.consultant_phone, status="online", takes_bookings=True)
            db.add(me)
            db.flush()
        me.role, me.phone, me.takes_bookings = "", settings.consultant_phone, True
        if me.status not in ("online", "busy"):
            me.status = "online"
        # every other staff row goes: anything that pointed at them now points at the consultant
        others = [s for s in rows if s.id != me.id]
        if others:
            ids = [s.id for s in others]
            db.query(WorkingHours).filter(WorkingHours.staff_id.in_(ids)).delete(synchronize_session=False)
            db.query(Appointment).filter(Appointment.staff_id.in_(ids)).update({Appointment.staff_id: me.id}, synchronize_session=False)
            db.query(Handoff).filter(Handoff.staff_id.in_(ids)).update({Handoff.staff_id: me.id}, synchronize_session=False)
            db.query(Callback).filter(Callback.counsellor_id.in_(ids)).update({Callback.counsellor_id: me.id, Callback.counsellor_name: "Consultant"}, synchronize_session=False)
            for s in others:
                db.delete(s)
        if not db.query(WorkingHours).filter(WorkingHours.staff_id == me.id).count():
            for wd in range(0, 6):   # Mon-Sat 10:00-18:00 counselling slots; edit working_hours to change
                db.add(WorkingHours(staff_id=me.id, weekday=wd, start=dtime(10, 0), end=dtime(18, 0)))
        db.commit()
    finally:
        db.close()


def _add_missing_columns() -> None:
    """Tiny migration for databases created before a column existed (create_all never alters tables)."""
    from sqlalchemy import inspect, text
    wanted = {"conversations": {"booking_type": "VARCHAR(12)", "pending_booking": "TEXT"},
              "courses": {"duration_text": "VARCHAR(40)", "details": "TEXT", "active": "BOOL DEFAULT 1"},
              "handoffs": {"callback_at": "DATETIME NULL", "call_status": "VARCHAR(12) DEFAULT ''",
                           "call_attempts": "INTEGER DEFAULT 0", "call_room": "VARCHAR(80) DEFAULT ''"},
              "callbacks": {"consultant_reply": "VARCHAR(10) DEFAULT ''", "kind": "VARCHAR(12) DEFAULT 'callback'"},
              "message_log": {"wamid": "VARCHAR(120) DEFAULT ''"}}
    insp = inspect(engine)
    with engine.begin() as conn:
        for table, cols in wanted.items():
            have = {c["name"] for c in insp.get_columns(table)}
            for name, sqltype in cols.items():
                if name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sqltype}"))
        # columns from removed features (Google Calendar): a NOT NULL leftover blocks every insert
        stale = {"appointments": ["calendar_event_id"], "staff": ["calendar_email"]}
        for table, cols in stale.items():
            have = {c["name"] for c in insp.get_columns(table)}
            for name in cols:
                if name in have:
                    try:
                        conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {name}"))
                    except Exception as e:  # very old SQLite: make it optional instead
                        logging.getLogger(__name__).warning("could not drop %s.%s (%s)", table, name, e)


def get_session() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
