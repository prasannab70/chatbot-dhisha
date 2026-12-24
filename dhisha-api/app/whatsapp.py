"""Meta WhatsApp Cloud API: send text, template, document, location; parse inbound webhook."""
from __future__ import annotations

import json
import logging

import httpx
from sqlalchemy.orm import Session

from .config import settings
from .db import MessageLog

log = logging.getLogger(__name__)
GRAPH = "https://graph.facebook.com/v21.0"


_HTTP: httpx.Client | None = None


def _http() -> httpx.Client:
    """One keep-alive connection to Meta: no new TLS handshake for every message."""
    global _HTTP
    if _HTTP is None:
        _HTTP = httpx.Client(timeout=15, limits=httpx.Limits(max_keepalive_connections=4, max_connections=8))
    return _HTTP


def _post(payload: dict) -> dict:
    if not settings.wa_token:  # not configured: log only (local dev)
        log.info("WA (dry-run) %s", json.dumps(payload)[:300])
        return {"dry_run": True}
    r = _http().post(
        f"{GRAPH}/{settings.wa_phone_number_id}/messages",
        headers={"Authorization": f"Bearer {settings.wa_token}"},
        json=payload,
        timeout=15,
    )
    if r.status_code >= 300:
        try:
            err = r.json().get("error", {})
        except Exception:
            err = {}
        code = int(err.get("code") or 0)
        log.error("WA send failed %s %s", r.status_code, r.text[:300])
        if code in RATE_LIMIT_CODES:
            raise RateLimited(f"WhatsApp rate limit ({code}): {err.get('error_data', {}).get('details', '')[:160]}")
        if code in WINDOW_CLOSED_CODES:
            raise WindowClosed(f"no open 24-hour window with this number (code {code})")
        raise RuntimeError(f"WhatsApp send failed: {r.status_code} (code {code})")
    res = r.json()
    try:
        what = payload.get("type", "")
        if what == "template":
            what = f"template {payload['template']['name']}"
        log.info("WA accepted %s to %s (id %s); delivery status follows on the webhook", what, payload.get("to"),
                 res.get("messages", [{}])[0].get("id", "?")[-12:])
    except Exception:
        pass
    return res


# Meta throttles: 131056 = too many messages between this business number and one user in a short time (test chats hit
# it fast); 130429 = throughput limit; 131048/131049 = quality/engagement limits. Retrying only makes it worse.
RATE_LIMIT_CODES = {131056, 130429, 131048, 131049, 80007}


class RateLimited(RuntimeError):
    pass


# 131047 = more than 24 h since the person last wrote to us (only a template may be sent); 131026 = undeliverable
WINDOW_CLOSED_CODES = {131047, 131026}


class WindowClosed(RuntimeError):
    pass


def _log(db: Session, to: str, kind: str, payload: dict, status: str = "sent", res: dict | None = None) -> None:
    wamid = ""
    try:
        wamid = (res or {}).get("messages", [{}])[0].get("id", "") or ""
    except Exception:
        pass
    db.add(MessageLog(channel="whatsapp", to=to, kind=kind, payload=json.dumps(payload)[:4000], status=status, wamid=wamid))


def window_open(db: Session, to: str, hours: int = 24) -> bool:
    """Has this number written to our WhatsApp in the last 24 hours? Meta accepts a free-form message to anyone
    (HTTP 200) but silently drops it afterwards (status 'failed', code 131047) when the person has not messaged us
    recently; only an approved template is delivered then. So the window is checked here, before sending."""
    from datetime import datetime, timedelta
    from .db import Message
    conv = f"wa:{digits(to)}"
    since = datetime.utcnow() - timedelta(hours=hours)
    try:
        last = db.query(Message).filter(Message.conversation_id == conv, Message.role == "user") \
                 .order_by(Message.id.desc()).first()
    except Exception:
        return True
    if not last or not last.created_at:
        return False
    # created_at may be stored in local time (older rows) or UTC: accept either reading
    return last.created_at >= since or last.created_at >= datetime.now() - timedelta(hours=hours)


def mark_status(db: Session, wamid: str, status: str, error_code: int = 0) -> "MessageLog | None":
    """Record a delivery status Meta reports for one of our messages (sent -> delivered / read / failed)."""
    row = db.query(MessageLog).filter(MessageLog.wamid == wamid).first() if wamid else None
    if row:
        row.status = (f"fail:{error_code}" if status == "failed" else status)[:12]
    return row


def digits(phone: str) -> str:
    """Meta wants country code + number, digits only."""
    d = "".join(ch for ch in phone if ch.isdigit())
    return d if len(d) > 10 else "91" + d


WELCOME_EVENT = "__welcome__"


def setup_conversational(prompts: list[str]) -> dict:
    """Turn on WhatsApp's welcome event and the tappable starter prompts ('ice breakers') for our number.
    One-time call (POST /admin/whatsapp-setup). Needs whatsapp_business_management on the token."""
    r = httpx.post(f"{GRAPH}/{settings.wa_phone_number_id}/conversational_automation",
                   headers={"Authorization": f"Bearer {settings.wa_token}"},
                   json={"enable_welcome_message": True, "prompts": [p[:80] for p in prompts[:4]]}, timeout=15)
    if r.status_code >= 300:
        raise RuntimeError(f"conversational_automation failed {r.status_code}: {r.text[:300]}")
    return r.json()


def send_text(db: Session, to: str, text: str) -> None:
    payload = {"messaging_product": "whatsapp", "to": digits(to), "type": "text", "text": {"body": text}}
    res = _post(payload)
    _log(db, to, "text", payload, res=res)


def send_buttons(db: Session, to: str, body: str, buttons: list[dict]) -> None:
    """Up to 3 tappable reply buttons under a message. Each button: {id, title<=20}."""
    payload = {"messaging_product": "whatsapp", "to": digits(to), "type": "interactive",
               "interactive": {"type": "button", "body": {"text": body[:1024]},
                               "action": {"buttons": [{"type": "reply", "reply": {"id": b["id"][:256], "title": b["title"][:20]}}
                                                      for b in buttons[:3]]}}}
    res = _post(payload)
    _log(db, to, "buttons", payload, res=res)


def send_list(db: Session, to: str, body: str, rows: list[dict], button: str = "Choose an option",
              section: str = "Options") -> None:
    """A 'pick one' list (up to 10 rows). Each row: {id, title<=24, description<=72}."""
    payload = {"messaging_product": "whatsapp", "to": digits(to), "type": "interactive",
               "interactive": {"type": "list", "body": {"text": body[:1024]},
                               "action": {"button": button[:20],
                                          "sections": [{"title": section[:24],
                                                        "rows": [{"id": r["id"][:200], "title": r["title"][:24],
                                                                  **({"description": r["description"][:72]} if r.get("description") else {})}
                                                                 for r in rows[:10]]}]}}}
    res = _post(payload)
    _log(db, to, "list", payload, res=res)


def send_link_button(db: Session, to: str, body: str, button: str, url: str) -> None:
    """A message with one tappable link button (WhatsApp 'cta_url'), e.g. 'Open dhishaai.com'."""
    payload = {"messaging_product": "whatsapp", "to": digits(to), "type": "interactive",
               "interactive": {"type": "cta_url", "body": {"text": body[:1024]},
                               "action": {"name": "cta_url", "parameters": {"display_text": button[:20], "url": url}}}}
    try:
        res = _post(payload)
        _log(db, to, "cta_url", payload, res=res)
    except RateLimited:
        raise
    except Exception as e:                      # older API / refused: plain text with the link
        log.warning("link button failed (%s); sending plain text", e)
        send_text(db, to, f"{body}\n{url}")


def typing(message_id: str) -> None:
    """Mark the person's message as read and show the typing dots while the reply is being written
    (Meta clears them when our message arrives, or after 25 s). Best effort, never raises."""
    if not settings.wa_token or not message_id:
        return
    try:
        _http().post(f"{GRAPH}/{settings.wa_phone_number_id}/messages",
                     headers={"Authorization": f"Bearer {settings.wa_token}"},
                     json={"messaging_product": "whatsapp", "status": "read", "message_id": message_id,
                           "typing_indicator": {"type": "text"}}, timeout=5)
    except Exception as e:
        log.debug("typing indicator failed: %s", e)


def recent_option_ids(db: Session, to: str, last: int = 2) -> set[str]:
    """Option ids shown to this number in the last few interactive messages, so the next menu can vary."""
    rows = db.query(MessageLog).filter(MessageLog.to == to, MessageLog.kind.in_(("list", "buttons"))) \
             .order_by(MessageLog.id.desc()).limit(last).all()
    ids: set[str] = set()
    for r in rows:
        try:
            act = json.loads(r.payload)["interactive"]["action"]
            for b in act.get("buttons", []):
                ids.add(b["reply"]["id"])
            for sec in act.get("sections", []):
                for row in sec.get("rows", []):
                    ids.add(row["id"])
        except Exception:
            pass
    return ids


def send_list_sections(db: Session, to: str, body: str, rows: list[dict], button: str = "Choose") -> None:
    """A list grouped into sections (each row carries 'section'); WhatsApp allows up to 10 rows in total."""
    groups: dict[str, list[dict]] = {}
    for r in rows[:10]:
        groups.setdefault(r.get("section") or "Options", []).append(r)
    payload = {"messaging_product": "whatsapp", "to": digits(to), "type": "interactive",
               "interactive": {"type": "list", "body": {"text": body[:1024]},
                               "action": {"button": button[:20],
                                          "sections": [{"title": title[:24],
                                                        "rows": [{"id": r["id"][:200], "title": r["title"][:24],
                                                                  **({"description": r["description"][:72]} if r.get("description") else {})}
                                                                 for r in grp]} for title, grp in groups.items()]}}}
    res = _post(payload)
    _log(db, to, "list", payload, res=res)


def send_reply(db: Session, to: str, text: str, options: list[dict] | None = None) -> None:
    """Disha's reply with tappable options: 1-3 options -> buttons, 4-10 -> a list, none -> plain text.
    A long reply is sent as text first, then a short prompt carrying the options."""
    options = [o for o in (options or []) if o.get("id") and o.get("title")]
    if not options:
        send_text(db, to, text)
        return
    body = text
    picker = len([o for o in options if o["id"].startswith("Tell me about the ")]) >= 2
    if picker:
        # the course list: no long text, just the picker (each row already shows name, duration and a few words)
        body = "Here are our courses. Tap *Choose*, pick one, and I will tell you all about it."
    elif len(text) > 1000:
        send_text(db, to, text)
        body = "Tap an option below:"
    try:
        if len(options) <= 3 and not picker:
            send_buttons(db, to, body, options)
        elif any(o.get("section") for o in options):
            send_list_sections(db, to, body, options, button="Choose")
        else:
            send_list(db, to, body, options, button="Choose", section="Tap to ask")
    except RateLimited as e:    # Meta is throttling this pair: a second attempt would be refused too
        log.warning("not sent (%s); will not retry", e)
        raise
    except Exception as e:      # interactive message refused (e.g. outside the 24h window): fall back to text
        log.warning("interactive message failed (%s); sending plain text", e)
        if body != "Tap an option below:":
            send_text(db, to, text)


def send_template(db: Session, to: str, name: str, params: list[str], lang: str = "en") -> None:
    payload = {
        "messaging_product": "whatsapp",
        "to": digits(to),
        "type": "template",
        "template": {
            "name": name,
            "language": {"code": lang},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}],
        },
    }
    res = _post(payload)
    _log(db, to, f"template:{name}", payload, res=res)


def send_template_document(db: Session, to: str, name: str, params: list[str], doc_url: str, filename: str,
                           lang: str = "en") -> None:
    """A Utility template whose header is a document (e.g. brochure_share): opens a conversation outside the window."""
    payload = {
        "messaging_product": "whatsapp", "to": digits(to), "type": "template",
        "template": {"name": name, "language": {"code": lang}, "components": [
            {"type": "header", "parameters": [{"type": "document", "document": {"link": doc_url, "filename": filename}}]},
            {"type": "body", "parameters": [{"type": "text", "text": p} for p in params]},
        ]},
    }
    res = _post(payload)
    _log(db, to, f"template:{name}", payload, res=res)


def send_document(db: Session, to: str, url: str, filename: str, caption: str = "") -> None:
    payload = {
        "messaging_product": "whatsapp",
        "to": digits(to),
        "type": "document",
        "document": {"link": url, "filename": filename, "caption": caption},
    }
    res = _post(payload)
    _log(db, to, "document", payload, res=res)


def send_location(db: Session, to: str, lat: float, lng: float, name: str, address: str) -> None:
    payload = {
        "messaging_product": "whatsapp",
        "to": digits(to),
        "type": "location",
        "location": {"latitude": lat, "longitude": lng, "name": name, "address": address},
    }
    res = _post(payload)
    _log(db, to, "location", payload, res=res)


def parse_inbound(body: dict) -> list[dict]:
    """Return [{from, name, text, message_id}] for text messages in a webhook payload."""
    out = []
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c["wa_id"]: c.get("profile", {}).get("name", "") for c in value.get("contacts", [])}
            for m in value.get("messages", []):
                if m.get("type") == "request_welcome":      # person opened the chat for the first time (welcome enabled)
                    out.append({"from": m["from"], "name": names.get(m["from"], ""), "text": WELCOME_EVENT,
                                "message_id": m["id"], "timestamp": int(m.get("timestamp") or 0)})
                    continue
                if m.get("type") == "text":
                    out.append({
                        "from": m["from"],
                        "name": names.get(m["from"], ""),
                        "text": m["text"]["body"],
                        "message_id": m["id"],
                        "timestamp": int(m.get("timestamp") or 0),
                    })
                elif m.get("type") == "interactive":
                    i = m["interactive"]
                    r = i.get("button_reply") or i.get("list_reply") or {}
                    text = r.get("id") or r.get("title", "")     # the id carries the full question behind the label
                    out.append({"from": m["from"], "name": names.get(m["from"], ""), "text": text, "message_id": m["id"],
                                "timestamp": int(m.get("timestamp") or 0)})
    return out
