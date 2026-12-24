"""What Disha says on a call, independent of the voice platform.

One caller turn in = (reply, transfer_number, end_call) out. The same agent, prompt, tools and model as the
website chat and WhatsApp decide every reply; this module only adds the phone-specific parts: the greeting,
"thank you / bye" shortcuts, "one moment, let me check" fillers, mis-heard brand names and digit handling.
Used by app/voice_worker.py (LiveKit). Everything here is blocking; the worker runs it in a thread.
"""
from __future__ import annotations

import re

from sqlalchemy import select

from . import agent
from .db import Handoff, Message, SessionLocal, Staff
from .speech import fix_brand, speakable, spoken_digits

GREETING = "Hello, thank you for calling DhishaAI Complete Analytics. This is Disha. How can I help you today?"
RETRY = "Sorry, I didn't quite get that. Could you say it once more?"
BUSY = "Sorry, one moment please, I'm a little busy. Could you say that again in a few seconds?"
GOODBYE = "Thank you for calling DhishaAI Complete Analytics. Have a wonderful day!"
HOLD = "Mm-hmm, go on."
FALLBACK = "Sorry, I'm having a little trouble on my side. Shall I ask our consultant to call you back?"
TRANSFER_FAILED = "Sorry, I couldn't connect the call just now. I've noted it, and {name} will call you back shortly."
CALLBACK_CONNECT = "You had scheduled a call back to talk to {name}. Please stay on the line while I connect you to {name}."
CALLBACK_MISSED = ("Sorry, {name} is not able to take the call right now. We will call you again shortly, as soon as "
                   "{name} is available. Thank you, and have a good day.")
# Said while a slow answer is being looked up, so the caller is not left in silence (rotates)
CHECKING = ["One moment, let me check that for you.", "Sure, give me a second while I check.",
            "Let me quickly look that up.", "Just a second, I'll check that for you."]

_THANKS = re.compile(r"^\W*(ok(ay)?\W*)?(thanks?|thank you|thank you (so|very) much|thanks a lot|thanks so much)\W*$", re.I)
# Caller is done: always ends the call
_BYE = re.compile(r"^\W*(ok(ay)?\W*)?((yes|yeah)\W*)?((thank you|thanks)( (so|very) much)?\W*)?"
                  r"(bye|bye bye|goodbye|good bye|see you|have a (nice|good|great) day|that'?s all|that is all|"
                  r"nothing else|no,? thanks?( you)?( so much)?|no,? that'?s (all|it)|i'?m (good|done|fine)|all good)\W*(bye|thank you|thanks)?\W*$", re.I)
# A plain "no" only means "I'm done" right after Disha asked "anything else?"
_NO_MORE = re.compile(r"^\W*(no|nope|nah|no no|not now|nothing|no,? nothing|no,? i'?m (good|fine|ok(ay)?)|that'?s it|no,? that'?s it|"
                      r"no,? (thank you|thanks)|no need|i'?m (good|fine|ok(ay)?))\W*$", re.I)
_ASKED_ELSE = re.compile(r"anything else", re.I)
_NUMBER_TALK = re.compile(r"\b(number|phone|mobile|whats ?app|contact|call me)\b", re.I)
_FILLER = re.compile(r"\b(my|phone|mobile|whats ?app|number|is|it'?s|it is|the|and|okay|ok|so|uh|um|hmm|plus|that'?s)\b|[\s,.\-+:]", re.I)
_NOISE = re.compile(r"^\W*(\(.*\)|unintelligible|inaudible|\[.*\])\W*$", re.I)


def partial_number(text: str) -> bool:
    """True when the caller has said only part of a phone number (fewer than 10 digits, nothing else)."""
    digits = "".join(re.findall(r"\d+", text))
    rest = _FILLER.sub("", re.sub(r"\d+", "", text))
    return 0 < len(digits) < 10 and not rest


def is_noise(text: str) -> bool:
    return bool(_NOISE.match(text))


def asked_else(reply: str | None) -> bool:
    return bool(_ASKED_ELSE.search(reply or ""))


def number_talk(text: str | None) -> bool:
    return bool(_NUMBER_TALK.search(text or ""))


def clean_heard(raw: str, number_mode: bool, first_question: bool) -> str:
    """Spoken digits -> digits; 'this AI', 'Dishay', 'Nishai' ... -> DhishaAI."""
    text = spoken_digits(raw, 2 if number_mode else 6)
    return fix_brand(text, first_question=first_question)


def turn(call_id: str, phone: str | None, text: str) -> tuple[str, str | None, bool]:
    """Runs one agent turn (blocking). Returns (reply, transfer_number, end_call)."""
    db = SessionLocal()
    try:
        conv_id = f"call:{call_id}"
        conv = agent.get_or_create_conversation(db, conv_id, "call", phone, "")
        was_muted = conv.muted
        reply = agent.run_turn(db, conv_id, text)
        db.refresh(conv)
        if conv.muted and not was_muted:  # handoff happened in this turn -> transfer the call
            h = db.scalars(select(Handoff).where(Handoff.conversation_id == conv_id, Handoff.staff_id.is_not(None))
                           .order_by(Handoff.id.desc())).first()
            staff = db.get(Staff, h.staff_id) if h else None
            if staff and staff.phone:
                number = "+" + "".join(ch for ch in staff.phone if ch.isdigit())
                return (reply or f"Connecting you to {staff.name} now, please hold."), number, False
        if reply is None:  # a human already owns this call
            return "", None, False
        return speakable(reply), None, False
    finally:
        db.close()


def transfer_target_name(call_id: str) -> str:
    """Name of the counsellor the last handoff on this call went to (for the 'will call you back' line)."""
    db = SessionLocal()
    try:
        h = db.scalars(select(Handoff).where(Handoff.conversation_id == f"call:{call_id}", Handoff.staff_id.is_not(None))
                       .order_by(Handoff.id.desc())).first()
        staff = db.get(Staff, h.staff_id) if h else None
        from .config import settings
        return (settings.consultant_name if settings.consultant_phone else staff.name) if staff else "our consultant"
    finally:
        db.close()


def note_opening(call_id: str, phone: str, name: str, text: str) -> None:
    """Outgoing call: start the conversation with Disha's opening line so the model knows why she called."""
    db = SessionLocal()
    try:
        conv_id = f"call:{call_id}"
        conv = agent.get_or_create_conversation(db, conv_id, "call", phone, name)
        db.add(Message(conversation_id=conv.id, role="assistant", content=text))
        db.commit()
    finally:
        db.close()


def small_talk(call_id: str, phone: str | None, text: str, asked_else_before: bool = False) -> tuple[str, bool] | None:
    """Answer 'thank you' / 'bye' / 'no, that's all' without the model (saves tokens and the rate limit).
    Returns (reply, end_call) or None. Skipped while a booking read-back is waiting for a yes/no."""
    done = bool(_BYE.match(text)) or (asked_else_before and bool(_NO_MORE.match(text)))
    thanks = bool(_THANKS.match(text))
    if not (done or thanks):
        return None
    db = SessionLocal()
    try:
        conv_id = f"call:{call_id}"
        conv = agent.get_or_create_conversation(db, conv_id, "call", phone, "")
        if conv.pending_booking or conv.muted:
            return None
        if thanks and asked_else_before:  # "thank you" in answer to "anything else?" also means they are done
            done = True
        reply = GOODBYE if done else "You're welcome! Is there anything else I can help you with?"
        db.add(Message(conversation_id=conv_id, role="user", content=text))
        db.add(Message(conversation_id=conv_id, role="assistant", content=reply))
        db.commit()
        return reply, done
    finally:
        db.close()


def opening_line(name: str, reason: str, counsellor: str = "") -> str:
    """Disha's first words on a call she placed (instead of the 'thanks for calling' greeting)."""
    hi = f"Hello {name}, " if name else "Hello, "
    if counsellor:   # callback: say why we are calling, then connect (the worker transfers right after this line)
        return f"{hi}this is Disha from DhishaAI Complete Analytics. " + CALLBACK_CONNECT.format(name=counsellor)
    if reason.lower().startswith("reminder:"):
        return (f"{hi}this is Disha from DhishaAI Complete Analytics. A quick reminder: {reason[9:].strip()}. "
                f"We look forward to seeing you. Is there anything you would like to ask before then?")
    about = f" I'm calling about {reason}." if reason else ""
    return f"{hi}this is Disha from DhishaAI Complete Analytics.{about} Is this a good time to talk?"
