"""One fixed answer per factual question.

The model runs at temperature 0, but the conversation history differs from caller to caller, so the same question
("what courses do you have?", "where is your office?") came back worded differently each time. This module keeps the
first answer given to a factual question and replays it, word for word, whenever the same question is asked again.

What is remembered: answers to questions that needed no personal context and changed nothing. Never remembered:
turns where a booking/callback/handoff is in progress, replies that use the caller's name or number, replies that
asked for a tool with side effects (book, save, send, callback, handoff), apologies/fallbacks, and the "quick"
regex replies. Matching ignores case, punctuation and common filler ("can you tell me", "please", "I want to know").

Stored in data/answer_cache.json, keyed by a version that changes when the website knowledge or the course catalogue
changes, so stale facts are dropped by themselves. POST /admin/clear-answers wipes it; ANSWER_CACHE=false turns it off.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path

from .config import settings

log = logging.getLogger(__name__)

FILE = Path(__file__).resolve().parent.parent / "data" / "answer_cache.json"
_lock = threading.Lock()
_mem: dict = {"version": "", "answers": {}}
_loaded = False

# tools whose result depends on the moment or that change something: a turn using them is never cached
_UNCACHEABLE_TOOLS = {"book_slot", "check_slots", "save_caller", "send_brochure", "handoff", "create_callback",
                      "get_available_staff", "get_directions", "send_directions"}
_FILLER = re.compile(r"^(hi|hello|hey|hai|ok|okay|so|and|please|pls|kindly|yes|tell me|can you tell me|could you tell me|"
                     r"i want to know|i would like to know|i wanted to know|can you|could you|would you|do you know|"
                     r"may i know|let me know|i need|i want|just|also|actually|basically|madam|sir|disha)\b[\s,:-]*", re.I)
_TRAIL = re.compile(r"[\s,.?!-]*(please|pls|thanks|thank you|disha|madam|sir|only|na|ya|right)?[\s,.?!-]*$", re.I)
_STOP = {"the", "a", "an", "your", "ur", "about", "regarding", "of", "for", "me", "us", "some", "what", "which", "do",
         "does", "you", "have", "has", "offer", "offering", "provide", "providing", "available", "there", "are", "is",
         "all", "list", "details", "detail", "information", "info", "know", "tell", "at", "in", "on", "to", "it", "its",
         "this", "that", "much", "many", "any", "like", "want", "would", "there", "s", "u", "r"}
# conversations that depend on the person (booking, callback, brochure, handoff, their details) are never replayed
_PERSONAL_Q = re.compile(r"\b(book|booking|demo|counsel|appointment|slot|schedule|callback|call me|call back|brochure|"
                         r"register|enrol|enroll|join|admission|apply|speak|talk to|connect|my name|my number|i am|i'm)\b", re.I)
_PERSONAL_A = re.compile(r"\b(your name|your (whatsapp )?number|contact number|share your|is the demo for|for yourself|"
                         r"which (date|day|time|slot)|what time|confirm|booked|scheduled|we will call|"
                         r"is online|is busy|free right now|busy right now|not in the office|not available right now)\b", re.I)
_SORRY = re.compile(r"\b(sorry|apolog|trouble|didn'?t (quite )?(get|catch)|try again|rate limit)", re.I)


def normalize(text: str) -> str:
    t = (text or "").strip().lower()
    t = re.sub(r"[^\w\s%+-]", " ", t)
    for _ in range(4):       # peel several leading fillers: "hi, can you please tell me ..."
        t2 = _FILLER.sub("", t, count=1)
        if t2 == t:
            break
        t = t2
    t = _TRAIL.sub("", t)
    t = re.sub(r"\b(fees?|cost|costs|price|pricing|charges?|how much)\b", "fee", t)
    t = re.sub(r"\b(courses?|programs?|programmes?|trainings?|classes)\b", "course", t)
    t = re.sub(r"\b(founders?|co-?founders?|owners?|directors?)\b", "founder", t)
    words = [w for w in t.split() if w not in _STOP]
    if len(words) > 1 and "course" in words and any(w not in ("course", "fee") for w in words):
        words.remove("course")          # "data science course fee" == "fee for data science"
    return " ".join(sorted(words))       # word order does not matter: "fee data science" == "data science fee"


def version() -> str:
    """Changes when the website knowledge or the course catalogue changes."""
    from . import course_docs, site_refresh
    try:
        kb = site_refresh.load().get("refreshed_at", "")
    except Exception:
        kb = ""
    try:
        courses = str(hash(course_docs._stamp()))
    except Exception:
        courses = ""
    from .prompt import PROMPT_VERSION
    return f"{kb}|{courses}|fees={int(bool(settings.quote_fees))}|{PROMPT_VERSION}"


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "answers" in data:
            _mem.update(data)
    except Exception:
        pass


def _save() -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_mem, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(FILE)
    except Exception:
        log.exception("could not save the answer cache")


def _check_version() -> None:
    v = version()
    if _mem.get("version") != v:
        if _mem.get("answers"):
            log.info("answer cache cleared: website or course data changed")
        _mem["version"], _mem["answers"] = v, {}


def enabled() -> bool:
    return bool(settings.answer_cache)


def lookup(question: str, channel: str) -> str | None:
    """A remembered answer for this question on this kind of channel (text vs call), or None."""
    if not enabled():
        return None
    key = normalize(question)
    if len(key) < 4 or _PERSONAL_Q.search(question):
        return None
    with _lock:
        _load()
        _check_version()
        hit = _mem["answers"].get(f"{_kind(channel)}|{key}")
    if hit:
        hit["hits"] = hit.get("hits", 0) + 1
        return hit["answer"]
    return None


def remember(question: str, answer: str, channel: str, *, tools_used: list[str], conv_has_context: bool,
             personal: tuple[str, ...] = ()) -> bool:
    """Keep this answer if the turn was purely factual. Returns True when stored."""
    if not enabled() or not answer or conv_has_context:
        return False
    if any(t in _UNCACHEABLE_TOOLS for t in tools_used):
        return False
    if _SORRY.search(answer) or len(answer) > 1800:
        return False
    if _PERSONAL_Q.search(question) or _PERSONAL_A.search(answer):
        return False
    low = answer.lower()
    if any(p and len(p) > 2 and p.lower() in low for p in personal):   # mentions the caller's name/number
        return False
    key = normalize(question)
    if len(key) < 4 or len(key) > 160:
        return False
    with _lock:
        _load()
        _check_version()
        k = f"{_kind(channel)}|{key}"
        if k in _mem["answers"]:
            return False
        _mem["answers"][k] = {"q": question[:200], "answer": answer, "at": int(time.time()), "hits": 0}
        _save()
    return True


def _kind(channel: str) -> str:
    return "call" if channel == "call" else "text"


def clear() -> int:
    with _lock:
        _load()
        n = len(_mem.get("answers", {}))
        _mem["answers"] = {}
        _save()
    return n


def status() -> dict:
    with _lock:
        _load()
        _check_version()
        rows = sorted(_mem["answers"].items(), key=lambda kv: -kv[1].get("hits", 0))
        return {"enabled": enabled(), "answers": len(rows), "file": str(FILE),
                "top": [{"key": k, "question": v["q"], "hits": v.get("hits", 0), "answer": v["answer"][:160]} for k, v in rows[:25]]}
