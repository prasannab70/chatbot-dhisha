"""Official course catalogue: fees, durations, syllabus and brochure PDFs.

Source of truth: data/courses/courses.json (edited by hand) and the PDFs in data/courses/brochures/.
On start, every minute, and on POST /admin/refresh-courses this module:
  - reads courses.json and the text of each brochure PDF (pypdf),
  - writes the course rows into the `courses` table (fee, duration, who it suits, module list, brochure link),
  - keeps a searchable syllabus text per course for "what is covered in ..." questions (facts_for()).
Changing a fee or a module = edit courses.json; changing a brochure = replace the PDF. Disha picks both up by
itself within a minute (the file modification times are watched), no restart needed.
Brochures are served at <PUBLIC_BASE_URL>/brochures/<file> so WhatsApp can fetch them (send_brochure).
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path

from .config import settings

log = logging.getLogger(__name__)

DIR = Path(__file__).resolve().parent.parent / "data" / "courses"
FILE = DIR / "courses.json"
BROCHURES = DIR / "brochures"

_lock = threading.Lock()
_cache: dict = {"stamp": None, "data": None, "text": {}}

_SYLLABUS_WORDS = re.compile(r"\b(syllabus|curriculum|module|modules|topics?|cover|covers|covered|teach|learn|content|"
                             r"what (do|will) (i|we)|fee|fees|cost|price|charges?|gst|duration|how long|hours|days|months|"
                             r"brochure|pdf|project|capstone|placement|prerequisite|eligib|who can join)\b", re.I)


def _stamp() -> tuple:
    files = [FILE] + (sorted(BROCHURES.glob("*.pdf")) if BROCHURES.exists() else [])
    return tuple((f.name, f.stat().st_mtime_ns) for f in files if f.exists())


def _pdf_text(path: Path, limit: int = 12000) -> str:
    try:
        from pypdf import PdfReader
        out = []
        for page in PdfReader(str(path)).pages:
            t = (page.extract_text() or "").strip()
            if t:
                out.append(re.sub(r"[ \t]+", " ", t))
        return "\n".join(out)[:limit]
    except Exception as e:  # a scanned/image PDF simply has no text; the module list in courses.json covers it
        log.warning("could not read %s: %s", path.name, e)
        return ""


def load(force: bool = False) -> dict:
    """The catalogue, re-read when courses.json or a brochure changed. Returns {} when the file is missing."""
    with _lock:
        stamp = _stamp()
        if force or stamp != _cache["stamp"] or _cache["data"] is None:
            if not FILE.exists():
                _cache.update(stamp=stamp, data={}, text={})
                return {}
            try:
                data = json.loads(FILE.read_text(encoding="utf-8"))
            except ValueError as e:
                log.error("data/courses/courses.json is not valid JSON: %s (keeping the previous version)", e)
                return _cache["data"] or {}
            text = {}
            for c in data.get("courses", []):
                f = BROCHURES / c.get("brochure", "") if c.get("brochure") else None
                text[c["id"]] = _pdf_text(f) if f and f.exists() else ""
            _cache.update(stamp=stamp, data=data, text=text)
            log.info("course catalogue loaded: %s courses", len(data.get("courses", [])))
        return _cache["data"] or {}


def courses() -> list[dict]:
    return list(load().get("courses", []))


def get(course_id: str) -> dict | None:
    return next((c for c in courses() if c["id"] == course_id), None)


def gst_percent() -> int:
    return int(load().get("gst_percent", 18) or 18)


def fee_text(c: dict) -> str:
    """'Rs 27,000 + 18% GST = Rs 31,860' (or just the total if no GST split is given)."""
    fee, total = int(c.get("fee_inr") or 0), int(c.get("fee_total_inr") or 0)
    if fee and total:
        return f"Rs {fee:,} + {gst_percent()}% GST = Rs {total:,} in total"
    if fee:
        return f"Rs {fee:,} + {gst_percent()}% GST"
    if total:
        return f"Rs {total:,} including GST"
    return ""


def brochure_url(c: dict) -> str:
    f = c.get("brochure")
    if not f or not (BROCHURES / f).exists():
        return ""
    from . import public_url
    base = public_url.base()
    return f"{base}/brochures/{f}" if base else f"/brochures/{f}"


def module_lines(c: dict) -> list[str]:
    return [f"{m.get('title', '')}: {'; '.join(m.get('topics', []))}" for m in c.get("modules", [])]


def details_text(c: dict) -> str:
    """What goes into courses.details (the get_courses tool shows it to the model)."""
    parts = [c.get("summary", "").strip()]
    if c.get("hours"):
        parts.append(f"Time: {c['hours']}.")
    if c.get("modules"):
        parts.append("Modules: " + " | ".join(module_lines(c)))
    return " ".join(p for p in parts if p)


def syllabus_text(course_id: str) -> str:
    """Module list from courses.json plus whatever text the brochure PDF contains."""
    load()
    c = get(course_id)
    if not c:
        return ""
    lines = [f"{c['name']} ({c.get('duration', '')}; fee {fee_text(c)})", c.get("summary", "")]
    lines += module_lines(c)
    pdf = _cache["text"].get(course_id, "")
    if pdf:
        lines.append("From the brochure: " + pdf[:4000])
    return "\n".join(x for x in lines if x)


def _mentioned(question: str) -> list[dict]:
    t = (question or "").lower()
    hits = []
    for c in courses():
        names = [c["name"].lower(), c["id"].replace("-", " ")] + [a.lower() for a in c.get("aliases", [])]
        if any(n and n in t for n in names):
            hits.append(c)
    return hits


def facts_for(question: str) -> str:
    """Syllabus and fee facts for the model when a question names a course and asks what it covers / costs."""
    if not courses() or not _SYLLABUS_WORDS.search(question or ""):
        return ""
    hits = _mentioned(question)
    if not hits:
        return ""
    blocks = []
    for c in hits[:2]:
        fee = f"fee {fee_text(c) or 'not published'}; " if settings.quote_fees else ""
        blocks.append(f"- {c['name']}: duration {c.get('duration', 'n/a')}; {fee}"
                      f"suited for: {c.get('suited_for', '')}\n  " + "\n  ".join(module_lines(c))[:3500])
    note = ("mention the fee only if the question asks about fee/cost/price" if settings.quote_fees
            else "fees are not quoted: for fee questions follow the FEES rule")
    return f"COURSE FACTS FOR THIS QUESTION (official catalogue; answer from these; {note}):\n" + "\n".join(blocks)


def apply(db) -> int:
    """Write the catalogue into the courses table. Returns the number of courses applied."""
    from .db import Course
    from .knowledge import NOT_ANNOUNCED
    data = load()
    rows = data.get("courses", [])
    if not rows:
        return 0
    ids = set()
    for c in rows:
        ids.add(c["id"])
        row = db.get(Course, c["id"]) or Course(id=c["id"])
        row.name = c["name"]
        row.track = c.get("track", row.track or "")
        row.fee_inr = int(c.get("fee_inr") or c.get("fee_total_inr") or 0)
        row.duration_weeks = 0
        row.duration_text = c.get("duration", "")
        row.mode = c.get("mode", "") or ""
        if c.get("next_batch"):
            from datetime import date
            try:
                row.next_batch = date.fromisoformat(c["next_batch"])
            except ValueError:
                pass
        elif row.next_batch is None:
            row.next_batch = NOT_ANNOUNCED
        row.suited_for = c.get("suited_for", "")
        row.details = details_text(c)
        row.brochure_url = brochure_url(c)
        row.active = c.get("active", True) is not False
        db.add(row)
    if data.get("only_these", True):
        for other in db.query(Course).all():
            if other.id not in ids and other.active:
                other.active = False
                db.add(other)
    db.commit()
    return len(rows)


def watch() -> None:
    """Scheduler job: re-apply when courses.json or a brochure changed."""
    if _stamp() == _cache["stamp"]:
        return
    from .db import SessionLocal
    db = SessionLocal()
    try:
        n = apply(db)
        log.info("course catalogue changed on disk: %s courses re-applied", n)
    except Exception:
        log.exception("could not apply the course catalogue")
    finally:
        db.close()


def status() -> dict:
    data = load()
    return {"file": str(FILE), "courses": [{"id": c["id"], "name": c["name"], "fee": fee_text(c), "duration": c.get("duration"),
                                           "brochure": brochure_url(c) or "missing", "modules": len(c.get("modules", []))}
                                          for c in data.get("courses", [])],
            "only_these": data.get("only_these", True), "public_base_url": __import__("app.public_url", fromlist=["base"]).base() or "(unknown yet: set PUBLIC_BASE_URL, or open the API once through its public address)"}
