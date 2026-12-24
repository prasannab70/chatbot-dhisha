"""Meta WhatsApp Cloud API webhook: verification (GET) and inbound messages (POST)."""
from __future__ import annotations

import json
import logging
import re
import time

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from .. import agent, whatsapp
from ..config import settings
from ..db import MessageLog, SessionLocal, get_session

log = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks/whatsapp", tags=["whatsapp"])


@router.get("")
def verify(hub_mode: str = Query(alias="hub.mode", default=""),
           hub_token: str = Query(alias="hub.verify_token", default=""),
           hub_challenge: str = Query(alias="hub.challenge", default="")):
    if hub_mode == "subscribe" and hub_token == settings.wa_verify_token:
        return PlainTextResponse(hub_challenge)
    raise HTTPException(403, "verification failed")


_GREETING_RE = __import__("re").compile(r"^\W*(hi+|hello+|hey+|hai|namaste|namaskara|good (morning|afternoon|evening)|hi disha|hello disha)\b[\s\W]*(disha|there|dhisha ?ai)?[\s\W]*$", re.I)


_THANKS_RE = re.compile(r"^\W*(thanks?( you| u)?( so much| a lot)?|thank you|thx|ty|ok(ay)?( thanks?)?|bye+|good ?bye|see you|that'?s all|done|great,? thanks?|cool|👍|🙏)[\s\W]*$", re.I)


def _is_greeting(text: str) -> bool:
    return len(text) <= 40 and bool(_GREETING_RE.match(text or ""))


def _wa_format(text: str) -> str:
    """WhatsApp formatting safety net: **bold** -> *bold*, "- " bullets -> "• ", no triple blank lines."""
    import re
    t = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    t = re.sub(r"(?m)^[ \t]*[-*][ \t]+", "• ", t)
    t = re.sub(r"(?m)^#+\s*", "", t)
    # "• Name: description" -> "• *Name:* description" (products, services, founders, course modules, briefing labels)
    t = re.sub(r"(?m)^(• )([^*:\n]{2,40}):(?=\s)", r"\1*\2:*", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def handle_message(phone: str, name: str, text: str, message_id: str = "") -> None:
    """Runs in the background so Meta gets its 200 within seconds."""
    db: Session = SessionLocal()
    try:
        if not (_is_greeting(text) or _THANKS_RE.match(text or "")):
            whatsapp.typing(message_id)        # blue ticks + "typing..." while the model works
        from .. import notify
        if notify.is_consultant(phone):            # the consultant answering a call-back request
            whatsapp.send_text(db, phone, notify.consultant_answer(db, text))
            db.commit()
            return
        conv_id = f"wa:{phone}"
        agent.get_or_create_conversation(db, conv_id, "chat", "+91 " + phone[-10:][:5] + " " + phone[-5:] if len(phone) >= 10 else phone, name)
        from .. import quick_replies
        from ..db import Message
        first_contact = db.query(Message).filter(Message.conversation_id == conv_id, Message.role == "user").count() == 0
        if text == whatsapp.WELCOME_EVENT or (first_contact and _is_greeting(text)):
            # they just opened the chat (welcome event) or said hi for the first time: Disha introduces herself
            # with the starter options, no model call needed
            hello = quick_replies.greeting()
            if name:
                hello = hello.replace("Hi, I'm", f"Hi {name.split()[0]}, I'm", 1)
            if text != whatsapp.WELCOME_EVENT:
                db.add(Message(conversation_id=conv_id, role="user", content=text))
            db.add(Message(conversation_id=conv_id, role="assistant", content=hello))
            db.commit()
            whatsapp.send_reply(db, phone, hello, [{"id": s, "title": quick_replies._SHORT.get(s, s)[:24], "description": ""}
                                                   for s in quick_replies.START])
            db.commit()
            return
        if text == whatsapp.WELCOME_EVENT:
            return
        if _is_greeting(text) or _THANKS_RE.match(text or ""):
            # a plain hi / thanks / bye: answer at once (no model call), with the explore menu under a greeting
            first = (name or "").split()[0] if name else ""
            if _is_greeting(text):
                hello = f"Hello{' ' + first if first else ''}! How can I help you with DhishaAI today? " \
                        "Ask me about our courses, a free demo class, a brochure, or talk to our consultant."
                opts = quick_replies.explore_rows(text, whatsapp.recent_option_ids(db, phone), done=agent.done_actions(db, conv_id))
            else:
                hello = f"You're welcome{', ' + first if first else ''}! Message me any time for courses, a demo class or our consultant. Have a great day!"
                opts = []
            db.add(Message(conversation_id=conv_id, role="user", content=text))
            db.add(Message(conversation_id=conv_id, role="assistant", content=hello))
            db.commit()
            whatsapp.send_reply(db, phone, hello, opts)
            db.commit()
            return
        if text.strip().lower() == quick_replies._OTHER_COURSES.lower():
            # "Other courses" after a briefing: the picker again, minus the courses already explained (no model call)
            done = agent.done_actions(db, conv_id)
            rows = quick_replies.picker_rows(done, exclude_briefed=True)
            body = "Here are our other courses. Tap *Choose*, pick one, and I will tell you all about it."
            if len(rows) <= 1:
                body = "You have seen all our courses. Tap *Choose* if you would like me to suggest the best one for you."
            db.add(Message(conversation_id=conv_id, role="user", content=text))
            db.add(Message(conversation_id=conv_id, role="assistant", content=body))
            db.commit()
            whatsapp.send_list(db, phone, body, rows, button="Choose", section="Courses")
            db.commit()
            return
        if text.strip().lower() == quick_replies.WEBSITE_ASK.lower():       # "Visit our website": a link button, no model call
            db.add(Message(conversation_id=conv_id, role="user", content=text))
            body = "Here is our website. I am right here if you want a brochure, a demo class or our consultant."
            db.add(Message(conversation_id=conv_id, role="assistant", content=body + "\n" + settings.website_url))
            db.commit()
            whatsapp.send_link_button(db, phone, body, "Open website", settings.website_url)
            db.commit()
            return
        t0 = time.monotonic()
        reply = agent.run_turn(db, conv_id, text)
        t1 = time.monotonic()
        if reply:
            from ..db import Conversation
            conv = db.get(Conversation, conv_id)
            whatsapp.send_reply(db, phone, _wa_format(reply),
                                quick_replies.options(reply, text, conv, agent.done_actions(db, conv_id),
                                                      whatsapp.recent_option_ids(db, phone)))
            db.commit()
            log.info("WA turn %s: think %.1f s, send %.1f s", phone[-5:], t1 - t0, time.monotonic() - t1)
        # reply None = a counsellor owns the thread; the console shows the message
    except whatsapp.RateLimited as e:
        log.warning("reply to %s not delivered: %s", phone, e)     # nothing else to do; Meta refuses every send for now
    except Exception:
        log.exception("whatsapp turn failed for %s", phone)
        try:
            whatsapp.send_text(db, phone, "Sorry, something went wrong on my side. Our consultant will get back to you shortly.")
            db.commit()
        except Exception:
            pass
    finally:
        db.close()


@router.post("")
async def inbound(request: Request, bg: BackgroundTasks):
    body = await request.json()
    msgs = whatsapp.parse_inbound(body)
    # one line per webhook so the terminal shows what Meta sent: messages, statuses (delivered/read), or other events
    kinds = []
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            v = change.get("value", {})
            kinds += [f"message:{m.get('type')}" for m in v.get("messages", [])]
            kinds += [f"status:{st.get('status')}" for st in v.get("statuses", [])]
            if not v.get("messages") and not v.get("statuses"):
                kinds.append(f"event:{change.get('field')}")
    log.info("WA webhook: %s%s", ", ".join(kinds) or "empty",
             "".join(f"  <- {m['from']}: {m['text'][:60]!r}" for m in msgs))
    statuses = [st for e in body.get("entry", []) for c in e.get("changes", []) for st in c.get("value", {}).get("statuses", [])]
    if statuses:
        bg.add_task(handle_statuses, statuses)
    for m in msgs:
        if not _first_time(m["message_id"]):
            log.info("WA duplicate delivery ignored: %s", m["message_id"])
            continue
        age = (time.time() - m["timestamp"]) / 60 if m.get("timestamp") else 0
        if age > settings.wa_max_message_age_minutes:
            log.info("WA stale message ignored (%.0f min old): %r", age, m["text"][:40])
            continue
        bg.add_task(handle_message, m["from"], m["name"], m["text"], m["message_id"])
    return {"status": "ok"}


def _first_time(message_id: str) -> bool:
    """True once per WhatsApp message id; Meta re-delivers (retries, backlog after downtime) and we answer once."""
    from ..db import WaInbox
    db = SessionLocal()
    try:
        if db.get(WaInbox, message_id):
            return False
        db.add(WaInbox(message_id=message_id))
        db.commit()
        return True
    except Exception:
        db.rollback()
        return False          # a concurrent insert of the same id: the other request handles it
    finally:
        db.close()


def handle_statuses(statuses: list[dict]) -> None:
    """Meta tells us afterwards whether each message was delivered. A 'failed' with code 131047/131026 means the
    person had not messaged us in 24 h, so the plain message was dropped: send the brochure again as the approved
    template, which Meta does deliver."""
    db = SessionLocal()
    try:
        for st in statuses:
            status = st.get("status", "")
            errs = st.get("errors") or []
            code = int((errs[0] if errs else {}).get("code") or 0)
            row = whatsapp.mark_status(db, st.get("id", ""), status, code)
            if status == "failed":
                log.warning("WA message to %s not delivered: %s %s", st.get("recipient_id"), code,
                            (errs[0] if errs else {}).get("title", ""))
            if status == "failed" and code in whatsapp.WINDOW_CLOSED_CODES and row and row.kind == "document" \
                    and settings.wa_template_brochure:
                try:
                    doc = json.loads(row.payload).get("document", {})
                    link, fname = doc.get("link", ""), doc.get("filename", "")
                    course = fname.replace(" - DhishaAI.pdf", "").strip() or "course"
                    already = db.query(MessageLog).filter(MessageLog.to == row.to, MessageLog.kind == f"template:{settings.wa_template_brochure}",
                                                          MessageLog.id > row.id).first()
                    if link and not already:
                        whatsapp.send_template_document(db, row.to, settings.wa_template_brochure, ["there", course], link, fname)
                        log.info("WA brochure to %s re-sent as template %s", row.to, settings.wa_template_brochure)
                except Exception as e:
                    log.warning("WA brochure template re-send to %s failed: %s", row.to, e)
        db.commit()
    except Exception as e:
        db.rollback()
        log.warning("WA status handling failed: %s", e)
    finally:
        db.close()
