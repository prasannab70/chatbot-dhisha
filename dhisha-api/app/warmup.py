"""Pre-answer the questions people tap most, so those replies come back instantly.

Every course briefing ("Tell me about the X course ..."), "What is covered in X?", and the company questions behind
the Explore DhishaAI menu (services, products, about, jobs, office) are asked once, in a throwaway conversation with
no name or number, and the answers land in the answer cache (app/answer_cache.py). A real person tapping the same
row then gets the stored answer in well under a second instead of waiting for the model.

Runs in a background thread shortly after start-up and again whenever the cache version changes (website refresh,
course file edit, prompt change). ANSWER_CACHE=false turns it off together with the cache.
"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)

_lock = threading.Lock()
_done_version = ""


def questions() -> list[str]:
    from . import course_docs, quick_replies
    qs: list[str] = []
    for c in course_docs.courses():
        if c.get("active", True) is False:
            continue
        qs.append(quick_replies.COURSE_ASK.format(name=c["name"]))
        qs.append(f"What is covered in {c.get('short_name') or c['name']}?")
    qs += [r["id"] for r in quick_replies.EXPLORE
           if r["id"] not in (quick_replies.WEBSITE_ASK, "Which course suits me?")]
    qs += ["What courses do you offer?", "Where is your office?", "About DhishaAI", "Tell me about DhishaAI", "Who are the founders of DhishaAI?", "Who are your clients?"]
    seen, out = set(), []
    for q in qs:
        if q not in seen:
            seen.add(q)
            out.append(q)
    return out


def run(reason: str = "") -> int:
    """Answer every warm-up question that is not cached yet. Returns how many were added."""
    from . import agent, answer_cache
    from .db import Conversation, Message, SessionLocal
    if not answer_cache.enabled():
        return 0
    global _done_version
    if not _lock.acquire(blocking=False):
        return 0
    added = 0
    try:
        v = answer_cache.version()
        todo = [q for q in questions() if not answer_cache.lookup(q, "chat")]
        if not todo:
            _done_version = v
            return 0
        log.info("answer warm-up%s: %d question(s) to pre-answer", f" ({reason})" if reason else "", len(todo))
        cid = f"warm:{int(time.time())}"
        db = SessionLocal()
        try:
            agent.get_or_create_conversation(db, cid, "chat", "unknown-warmup", "")
            for q in todo:
                try:
                    if answer_cache.lookup(q, "chat"):
                        continue
                    agent.run_turn(db, cid, q)
                    added += int(bool(answer_cache.lookup(q, "chat")))
                    # keep the throwaway conversation short so each answer is written without context
                    db.query(Message).filter(Message.conversation_id == cid).delete()
                    db.commit()
                except Exception as e:
                    db.rollback()
                    log.warning("warm-up skipped %r: %s", q[:60], e)
            db.query(Message).filter(Message.conversation_id == cid).delete()
            c = db.get(Conversation, cid)
            if c:
                db.delete(c)
            db.commit()
        finally:
            db.close()
        _done_version = v
        log.info("answer warm-up done: %d answer(s) stored, %d question(s) not cacheable", added, len(todo) - added)
        return added
    finally:
        _lock.release()


def tick() -> None:
    """Scheduler job: warm up again when the website / courses / prompt changed."""
    from . import answer_cache
    if answer_cache.enabled() and answer_cache.version() != _done_version:
        threading.Thread(target=run, args=("data changed",), daemon=True).start()


def start_later(delay: int = 20) -> None:
    def _go():
        time.sleep(delay)
        try:
            run("start-up")
        except Exception:
            log.exception("warm-up failed")
    threading.Thread(target=_go, daemon=True).start()
