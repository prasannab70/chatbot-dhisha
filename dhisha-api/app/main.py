"""Disha receptionist API.

    uvicorn app.main:app --reload

Endpoints
  POST /chat                      local test of the agent without WhatsApp (same loop)
  /tools/*                        the nine tools over HTTP (Bearer CONSOLE_TOKEN)
  GET|POST /webhooks/whatsapp     Meta Cloud API verification and inbound messages
  /voice/token, /phone/*          voice calls through LiveKit (worker: python -m app.voice_worker)
  /console/*                      receptionist screen data and actions
  GET /health
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import agent, scheduler
from .db import get_session, init_db
from .routers import console, phone, tools, voice, whatsapp

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    _seed_if_empty()
    _use_website_courses()
    _apply_course_catalogue()
    import asyncio
    from . import callbacks
    callbacks.MAIN_LOOP = asyncio.get_running_loop()
    scheduler.start()
    yield
    scheduler.scheduler.shutdown(wait=False)


def _seed_if_empty() -> None:
    """A brand-new database gets the starter courses, counsellors and demo slots (edit them in the database or through the admin portal later)."""
    from sqlalchemy import select
    from .db import Course, SessionLocal
    db = SessionLocal()
    try:
        empty = db.scalar(select(Course)) is None
    finally:
        db.close()
    if empty:
        from .seed import seed
        seed()


def _apply_course_catalogue() -> None:
    """Fees, syllabus and brochures from data/courses/ (the official list) go on top of whatever else is in the table."""
    from . import course_docs
    from .db import SessionLocal
    db = SessionLocal()
    try:
        n = course_docs.apply(db)
        logging.getLogger("startup").info("course catalogue: %s courses from data/courses/courses.json", n)
        from . import callbacks
        logging.getLogger("startup").info("callbacks: Disha calls back between %s (CALLBACK_CALL_HOURS=%s)",
                                          callbacks.call_window_text(), _settings.callback_call_hours)
    except Exception:
        logging.getLogger("startup").exception("could not apply data/courses/courses.json")
    finally:
        db.close()


def _use_website_courses() -> None:
    """Courses come from dhishaai.com (app/knowledge.py) unless WordPress sync is configured."""
    from .config import settings as cfg
    from .db import SessionLocal
    from .knowledge import apply_website_courses
    if cfg.wp_base_url:
        return
    db = SessionLocal()
    try:
        apply_website_courses(db)
    except Exception:
        logging.getLogger("startup").exception("could not apply website courses")
    finally:
        db.close()


app = FastAPI(title="Disha Front Desk API", version="0.1.0", lifespan=lifespan)
from .config import settings as _settings
_origins = [o.strip() for o in _settings.allowed_origins.split(",") if o.strip()] or ["*"]
app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_methods=["*"], allow_headers=["*"])
app.include_router(tools.router)
app.include_router(whatsapp.router)
app.include_router(voice.router)
app.include_router(phone.router)

# "Talk to Disha AI" page: http://localhost:8000/disha/
from pathlib import Path as _Path
from fastapi.staticfiles import StaticFiles as _StaticFiles
_voice_dir = _Path(__file__).resolve().parent.parent / "static" / "disha-voice"
if _voice_dir.is_dir():
    app.mount("/disha", _StaticFiles(directory=str(_voice_dir), html=True), name="disha-voice")
# Test chat page for checking the chat end to end before the website front end exists: http://localhost:8000/test-chat/
_test_dir = _Path(__file__).resolve().parent.parent / "static" / "test-chat"
if _test_dir.is_dir():
    app.mount("/test-chat", _StaticFiles(directory=str(_test_dir), html=True), name="test-chat")
# Brochure PDFs (data/courses/brochures/) for WhatsApp and the web chat: http://localhost:8000/brochures/<file>.pdf
_brochure_dir = _Path(__file__).resolve().parent.parent / "data" / "courses" / "brochures"
if _brochure_dir.is_dir():
    app.mount("/brochures", _StaticFiles(directory=str(_brochure_dir)), name="brochures")
@app.middleware("http")
async def _remember_public_host(request, call_next):
    # learn the public address (ngrok / disha.dhishaai.com) from real traffic, for brochure links
    from . import public_url
    h = request.headers
    public_url.note_request(h.get("x-forwarded-proto", request.url.scheme), h.get("x-forwarded-host", h.get("host", "")))
    return await call_next(request)


app.include_router(console.router)


@app.get("/")
def root():
    return {"service": "Disha API", "docs": "/docs", "health": "/health", "voice_page": "/disha/", "test_chat": "/test-chat/",
            "website_chat": "POST /web/chat (X-Site-Key)", "data": "/console/* (Bearer CONSOLE_TOKEN; /console/tables/{name}/csv)",
            "whatsapp_webhook": "/webhooks/whatsapp", "voice": "LiveKit worker: python -m app.voice_worker start"}


@app.get("/health")
def health():
    from . import callbacks
    from .config import settings
    from . import prompt, quick_replies
    return {"ok": True, "callback_hours": settings.callback_call_hours, "callbacks_between": callbacks.call_window_text(),
            "auto_callback_calls": callbacks.outbound_ready(), "prompt_version": prompt.PROMPT_VERSION,
            "quick_replies_version": getattr(quick_replies, "VERSION", "?")}


@app.get("/admin/options-preview")
def options_preview(reply: str, text: str = "", channel: str = "wa"):
    """Debug: which buttons / list rows WhatsApp (or which chips the website) would get for a given reply."""
    from . import quick_replies
    conv = type("C", (), {"pending_booking": None, "course_id": None})()
    done = {"brochure": set(), "booked": False, "callback": False, "covered": set()}
    if channel == "web":
        return {"suggestions": quick_replies.filter_done(quick_replies.suggestions(reply, text, conv), done, text)}
    return {"options": quick_replies.options(reply, text, conv, done, set()), "version": getattr(quick_replies, "VERSION", "?")}


@app.get("/agent/check")
def agent_check():
    """One tiny model call per provider in use, so the setup can be verified from the demo page or curl."""
    from .config import settings
    if settings.llm_mode.lower() == "hybrid":
        out = {"ok": True, "mode": "hybrid"}
        for role in ("basic", "complex"):
            p = getattr(settings, f"hybrid_{role}_provider").lower()
            info = agent.provider_info(p)
            try:
                out[role] = {"provider": p, "model": info["model"], "reply": agent.ping_model(p)}
            except Exception as e:
                raise HTTPException(502, f"hybrid {role} [{p} / {info['model']}] model call failed ({type(e).__name__}): {str(e)[:300]}")
        return out
    info = agent.provider_info()
    try:
        reply = agent.ping_model()
        return {"ok": True, "mode": "single", "provider": info["provider"], "model": info["model"], "reply": reply}
    except Exception as e:
        raise HTTPException(502, f"[{info['provider']} / {info['model']}] Model call failed ({type(e).__name__}): {str(e)[:300]}")


@app.get("/agent/providers")
def agent_providers():
    """Which providers are usable right now (key present or no key needed), and which mode/provider is active."""
    from .config import settings
    rows = [
        {"provider": "groq", "model": settings.groq_model, "ready": bool(settings.groq_api_key), "note": "free tier"},
        {"provider": "ollama", "model": settings.ollama_model, "ready": True, "note": "local, needs `ollama serve`"},
        {"provider": "anthropic", "model": settings.anthropic_model, "ready": bool(settings.anthropic_api_key), "note": "paid"},
        {"provider": "openai", "model": settings.openai_model, "ready": bool(settings.openai_api_key), "note": "paid"},
    ]
    hybrid = {"basic": settings.hybrid_basic_provider.lower(), "complex": settings.hybrid_complex_provider.lower()}
    mode = settings.llm_mode.lower()
    return {"mode": mode, "active": "hybrid" if mode == "hybrid" else settings.llm_provider.lower(),
            "hybrid": hybrid, "providers": rows}


class ProviderIn(BaseModel):
    provider: str                 # groq | ollama | anthropic | openai | hybrid
    model: str | None = None      # single mode: optional model name for that provider
    basic: str | None = None      # hybrid mode: provider for simple questions
    complex: str | None = None    # hybrid mode: provider for complex questions


@app.put("/agent/provider", dependencies=[Depends(tools.require_token)])
def set_provider(inp: ProviderIn):
    """Switch provider or mode at runtime (until restart; put it in .env to make it permanent)."""
    from .config import settings
    p = inp.provider.lower()
    before = (settings.llm_mode, settings.llm_provider, settings.hybrid_basic_provider, settings.hybrid_complex_provider)
    if p == "hybrid":
        basic, complex_ = (inp.basic or settings.hybrid_basic_provider).lower(), (inp.complex or settings.hybrid_complex_provider).lower()
        if basic not in agent.PROVIDERS or complex_ not in agent.PROVIDERS:
            raise HTTPException(422, f"basic and complex must each be one of {', '.join(agent.PROVIDERS)}")
        settings.llm_mode, settings.hybrid_basic_provider, settings.hybrid_complex_provider = "hybrid", basic, complex_
        try:
            return agent_check()
        except HTTPException as e:
            settings.llm_mode, settings.llm_provider, settings.hybrid_basic_provider, settings.hybrid_complex_provider = before
            raise HTTPException(502, f"not switched: {e.detail}")
    if p not in agent.PROVIDERS:
        raise HTTPException(422, "provider must be groq, ollama, anthropic, openai or hybrid")
    prev_model = getattr(settings, f"{p}_model")
    settings.llm_mode, settings.llm_provider = "single", p
    if inp.model:
        setattr(settings, f"{p}_model", inp.model.strip())
    info = agent.provider_info()
    try:
        reply = agent.ping_model()
        return {"ok": True, "mode": "single", "provider": info["provider"], "model": info["model"], "reply": reply}
    except Exception as e:
        settings.llm_mode, settings.llm_provider, settings.hybrid_basic_provider, settings.hybrid_complex_provider = before
        setattr(settings, f"{p}_model", prev_model)
        raise HTTPException(502, f"[{info['provider']} / {info['model']}] not switched: model call failed ({type(e).__name__}): {str(e)[:200]}")


# ---- Website channel (called by the WordPress plugin's server-side proxy, never by the browser directly) ----
import time as _time
from collections import defaultdict, deque
from fastapi import Header, Request

_hits: dict[str, deque] = defaultdict(deque)


def _rate_limited(key: str) -> bool:
    now = _time.time(); q = _hits[key]
    while q and q[0] < now - 60:
        q.popleft()
    if len(q) >= _settings.web_rate_limit_per_minute:
        return True
    q.append(now); return False


class WebChatIn(BaseModel):
    visitor_id: str
    text: str
    name: str | None = None
    phone: str | None = None


@app.post("/web/chat")
def web_chat(inp: WebChatIn, request: Request, db: Session = Depends(get_session), x_site_key: str = Header(default="")):
    if x_site_key != _settings.site_key:
        raise HTTPException(401, "bad site key")
    vid = "".join(ch for ch in inp.visitor_id if ch.isalnum() or ch in "-_")[:40]
    if not vid or not inp.text.strip():
        raise HTTPException(422, "visitor_id and text are required")
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0].strip()
    if _rate_limited(ip) or _rate_limited("v:" + vid):
        raise HTTPException(429, "too many messages; please wait a minute")
    conv_id = f"web:{vid}"
    agent.get_or_create_conversation(db, conv_id, "chat", inp.phone, inp.name or "")
    try:
        reply = agent.run_turn(db, conv_id, inp.text.strip()[:2000])
    except Exception as e:
        logging.getLogger("web").exception("agent failed")
        raise HTTPException(502, f"Agent failed ({type(e).__name__})")
    from sqlalchemy import func
    from .db import Message
    last_id = db.scalar(select(func.max(Message.id)).where(Message.conversation_id == conv_id,
                                                           Message.role.in_(("assistant", "human")))) or 0
    from . import quick_replies
    from .db import Conversation
    conv = db.get(Conversation, conv_id)
    return {"reply": reply, "muted": reply is None, "conversation_id": conv_id, "last_id": last_id,
            "suggestions": quick_replies.filter_done(quick_replies.suggestions(reply, inp.text, conv), agent.done_actions(db, conv_id), inp.text)}


@app.get("/web/greeting")
def web_greeting(x_site_key: str = Header(default="")):
    """What the widget shows before the visitor types anything: Disha's opening line and tap-to-ask suggestions."""
    if x_site_key != _settings.site_key:
        raise HTTPException(401, "bad site key")
    from . import quick_replies
    return {"text": quick_replies.greeting(), "suggestions": quick_replies.START}


@app.get("/web/messages")
def web_messages(visitor_id: str, after: int = 0, db: Session = Depends(get_session), x_site_key: str = Header(default="")):
    """Counsellor replies the website visitor has not seen yet (the widget polls this after a handoff)."""
    if x_site_key != _settings.site_key:
        raise HTTPException(401, "bad site key")
    from .db import Conversation, Message
    vid = "".join(ch for ch in visitor_id if ch.isalnum() or ch in "-_")[:40]
    conv_id = f"web:{vid}"
    conv = db.get(Conversation, conv_id)
    if not conv:
        return {"messages": [], "muted": False, "last_id": after}
    rows = db.scalars(select(Message).where(Message.conversation_id == conv_id, Message.id > after,
                                            Message.role.in_(("human", "assistant"))).order_by(Message.id)).all()
    return {"messages": [{"id": m.id, "from": "counsellor" if m.role == "human" else "disha", "text": m.content} for m in rows],
            "muted": bool(conv.muted), "last_id": rows[-1].id if rows else after}


@app.post("/admin/refresh-website", dependencies=[Depends(tools.require_token)])
def refresh_website_now():
    """Re-read dhishaai.com now (the same job also runs every night)."""
    from . import site_refresh
    return site_refresh.refresh()


@app.post("/admin/refresh-courses", dependencies=[Depends(tools.require_token)])
def refresh_courses_now():
    """Re-read data/courses/courses.json and the brochure PDFs now (also happens by itself within a minute of a change)."""
    from . import course_docs
    from .db import SessionLocal
    course_docs.load(force=True)
    db = SessionLocal()
    try:
        n = course_docs.apply(db)
    finally:
        db.close()
    return {"applied": n, **course_docs.status()}


@app.post("/admin/clear-answers", dependencies=[Depends(tools.require_token)])
def clear_answers():
    """Forget the remembered answers (they also clear by themselves when website or course data changes)."""
    from . import answer_cache
    return {"cleared": answer_cache.clear()}


@app.get("/admin/answers", dependencies=[Depends(tools.require_token)])
def answers_status():
    """What Disha answers from memory: the most-asked questions and the fixed answer for each."""
    from . import answer_cache
    return answer_cache.status()


@app.get("/admin/courses-status", dependencies=[Depends(tools.require_token)])
def courses_status():
    """What the course catalogue holds: fees, durations, brochure links."""
    from . import course_docs
    return course_docs.status()


@app.get("/admin/website-status", dependencies=[Depends(tools.require_token)])
def website_status():
    """When the website knowledge was last refreshed, and what it holds."""
    from . import site_refresh
    from .config import settings as cfg
    data = site_refresh.load()
    return {"enabled": cfg.website_refresh_enabled, "every_hours": cfg.website_refresh_hours, "website": cfg.website_url,
            "refreshed_at": data.get("refreshed_at"), "using": "live website copy" if data.get("pages") else "nothing yet (refresh pending or failed)",
            "pages": [{"name": p["name"], "url": p["url"], "sections": len(p["chunks"]), "chars": p.get("chars"),
                       "coverage": p.get("coverage"),
                       "check": "low coverage: open /admin/website-page?url=... and compare with the page" if (p.get("coverage") or 1) < 0.5 else "",
                       "fetched_at": p.get("fetched_at")} for p in data.get("pages", [])],
            "last_refresh": data.get("last_report"),
            "how_to_check": "coverage = text Disha kept / text a browser shows (header/footer are kept once under 'Site-wide'). "
                            "Open /admin/website-page?url=<page url> to read exactly what Disha knows about a page.",
            "course_updates": data.get("course_updates", {})}


@app.post("/admin/whatsapp-setup", dependencies=[Depends(tools.require_token)])
def whatsapp_setup(authorization: str = Header(default="")):
    """One-time: enable WhatsApp's welcome event (Disha greets as soon as someone opens the chat) and the four
    tappable starter prompts shown in an empty chat. Needs WA_TOKEN with whatsapp_business_management."""
    if authorization != f"Bearer {_settings.console_token}":
        raise HTTPException(401, "bad token")
    from . import whatsapp, quick_replies
    prompts = ["What courses do you offer?", "Book a free demo class", "Talk to our consultant", "Where is your office?"]
    try:
        return {"ok": True, "meta": whatsapp.setup_conversational(prompts), "prompts": prompts}
    except Exception as e:
        raise HTTPException(502, str(e))


@app.get("/admin/website-page", dependencies=[Depends(tools.require_token)])
def website_page(url: str):
    """Exactly what Disha knows about one page of the website (every section, full text)."""
    from . import site_refresh
    want = url.rstrip("/").lower()
    for p in site_refresh.load().get("pages", []):
        if p["url"].rstrip("/").lower() == want or p["url"].rstrip("/").lower().endswith("/" + want.strip("/")):
            return {"url": p["url"], "name": p["name"], "coverage": p.get("coverage"), "fetched_at": p.get("fetched_at"),
                    "sections": p["chunks"]}
    raise HTTPException(404, "that page is not in the website knowledge; see /admin/website-status for the list")


@app.get("/admin/lms-status", dependencies=[Depends(tools.require_token)])
def lms_status():
    """What has reached the DhishaAI Admin Portal, what is waiting, and the last error."""
    from . import lms
    return lms.status()


@app.post("/admin/lms-check", dependencies=[Depends(tools.require_token)])
def lms_check():
    """Sign in to the admin portal once, to prove the address and account work."""
    from . import lms
    try:
        return lms.check()
    except Exception as e:
        raise HTTPException(502, str(e)[:300])


@app.post("/admin/lms-retry", dependencies=[Depends(tools.require_token)])
def lms_retry():
    """Queue every failed portal sync again and send now."""
    from . import lms
    n = lms.retry_failed()
    return {"requeued": n, **lms.flush()}


@app.post("/admin/sync-courses", dependencies=[Depends(tools.require_token)])
def sync_courses_now():
    from . import wp_sync
    if not _settings.wp_base_url:
        raise HTTPException(422, "WP_BASE_URL is not set")
    return {"synced": wp_sync.sync_courses()}


class ChatIn(BaseModel):
    conversation_id: str
    text: str
    channel: str = "chat"
    phone: str | None = None
    name: str = ""


@app.post("/chat")
def chat(inp: ChatIn, db: Session = Depends(get_session)):
    """Talk to Disha directly (for local testing and the demo page)."""
    agent.get_or_create_conversation(db, inp.conversation_id, inp.channel, inp.phone, inp.name)
    try:
        reply = agent.run_turn(db, inp.conversation_id, inp.text)
    except Exception as e:
        logging.getLogger("chat").exception("agent failed")
        raise HTTPException(502, f"Agent failed ({type(e).__name__}): {str(e)[:300]}")
    return {"reply": reply, "muted": reply is None}
