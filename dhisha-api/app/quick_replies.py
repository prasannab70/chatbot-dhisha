"""Opening message and tap-to-ask suggestions for the website chat.

The PHP widget shows GREETING before the visitor types anything (GET /web/greeting) and renders `suggestions`
from every POST /web/chat reply as buttons; tapping one sends that text as the next message. The suggestions are
picked here from what Disha just said, so a non-technical visitor always has an obvious next step.
"""
from __future__ import annotations

import re

from .config import settings

VERSION = "2026-12-24h"   # shown by GET /health, to check the server runs the current file

GREETING = ("Hi, I'm Disha from {name}. I can tell you about our courses, book a free demo class, share a brochure, "
            "give you our office details or connect you to our consultant. What would you like to know?")

START = ["What courses do you offer?", "Which course suits me?", "Book a free demo class",
         "Talk to our consultant", "Where is your office?", "About DhishaAI"]

_ASKS_DETAILS = re.compile(r"\b(choose a (day|date|time|slot)|time between|which time|what time works|your (whatsapp |contact |phone )?number|share your|which date|what date|what time|"
                           r"time would be best|which day|what day|day and time|date and time|when would you like|when should we|"
                           r"(tell|give|share|send|let) (me|us)( know)?\b[^.?!]{0,30}\b(day|date|time|number|name)|"
                           r"may i (have|know) your|could you (share|tell|give)|preferred (day|date|time|slot))\b", re.I)
_CONFIRM = re.compile(r"\b(shall i confirm|shall i go ahead|shall i proceed|proceed with the change|confirm this( now)?|"
                      r"confirm\?|is that correct|is that right|shall i book (it|this|that)|shall i cancel)\b", re.I)
_CHANGE_Q = re.compile(r"\b(cancel|change|reschedul|existing (demo|booking|class)|new slot|instead)\b", re.I)
_COUNSELLOR = re.compile(r"\b(counsellor|consultant|call you back|callback|call back)\b", re.I)
_FEE = re.compile(r"\b(fee|fees|gst|rs\.? ?\d)\b", re.I)
_ASKED_COURSES = re.compile(r"\b(courses?|programs?|programmes?|trainings?|classes|batch|learn|study|suits? me|suggest)\b", re.I)
# offers Disha makes that deserve a plain yes / no
_OFFER_CALLBACK = re.compile(r"\b(schedule|arrange|book)\b[^.?!]{0,12}\bcall ?back\b|\bcall you back\b", re.I)
_OFFER_BROCHURE = re.compile(r"\b(send|share|like)\b[^.?!]{0,40}\bbrochure\b[^.?!]{0,30}\?", re.I)
_OFFER_DEMO = re.compile(r"\b(book|like|want|shall i)\b[^.?!]{0,40}\bdemo\b[^.?!]{0,30}\?", re.I)
_SENT_BROCHURE = re.compile(r"\b(here is|here's|sent|shared|attached)\b[^.?!]{0,40}\bbrochure\b|\bbrochure\b[^.?!]{0,20}\b(sent|above|attached)\b", re.I)
_OFFER_CONSULTANT = re.compile(r"\b(talk|speak) to our consultant\b[^.?!]{0,60}\?", re.I)

# how a suggestion text is shown on a WhatsApp button (max 20 chars) or list row (max 24 chars)
_SHORT = {
    "What courses do you offer?": "Our courses", "Which course suits me?": "Suggest a course",
    "Book a free demo class": "Free demo class", "Talk to our consultant": "Talk to consultant",
    "Where is your office?": "Office location", "About DhishaAI": "About DhishaAI", "Tell me about DhishaAI: who you are, since when, your founders, and your clients": "About DhishaAI",
    "Yes, confirm": "Yes, confirm", "No, change it": "No, change it", "Yes, change it": "Yes, change it", "No, keep my booking": "No, keep it",
    "Schedule a call back": "Schedule a call back", "Yes, schedule a call back": "Yes, call me back",
    "Yes, send the brochure": "Yes, send brochure", "Yes, book a demo class": "Yes, book a demo",
    "No, thanks": "No, thanks",
}
# what tapping a course row really asks for: the full briefing, not a one-liner
COURSE_ASK = "Tell me about the {name} course: what it is, who it is for, what I will learn, what I can do after it, and the duration"


def greeting() -> str:
    return GREETING.format(name=settings.office_name)


def _course_names() -> list[dict]:
    from . import course_docs
    out = []
    for c in course_docs.courses():
        if c.get("active", True) is False:
            continue
        out.append({"name": c["name"], "short": c.get("short_name") or c["name"],
                    "keys": [c["name"].lower(), c["id"].replace("-", " ")] + [a.lower() for a in c.get("aliases", [])]})
    return out


_COMPANY = re.compile(r"dhisha\s*ai\s*complete\s*analytics|complete\s*analytics|dhisha\s*ai", re.I)


def _mentioned(text: str) -> list[dict]:
    t = _COMPANY.sub(" ", text or "").lower()      # "DhishaAI Complete Analytics" is the company, not a course
    hits = []
    for c in _course_names():
        if any(k and k in t for k in c["keys"]):
            hits.append(c)
    return hits


def _lists_courses(reply: str) -> bool:
    """True when the reply is the course list: at least two bullet lines that start with a course name."""
    n = 0
    for line in (reply or "").splitlines():
        t = re.sub(r"^\s*[-•*]\s*\**", "", line).strip().lower()
        if t and any(t.startswith(k) for c in _course_names() for k in c["keys"] if len(k) > 4):
            n += 1
    return n >= 2


def suggestions(reply: str | None, user_text: str, conv) -> list[str]:
    """Up to 5 short things the visitor is likely to tap next."""
    if not reply:
        return []
    if _CONFIRM.search(reply):
        if _CHANGE_Q.search(reply):          # "shall I cancel the existing one and book this instead?"
            return ["Yes, change it", "No, keep my booking"]
        return ["Yes, confirm", "No, change it"]
    offering = re.search(r"\b(or )?i can (schedule|arrange) a call ?back\b", reply, re.I)
    if _ASKS_DETAILS.search(reply) and not offering:   # Disha asked for a name, number, date or time: let them type it
        return []
    one = _mentioned(reply)
    if _SENT_BROCHURE.search(reply):          # the PDF just went out: next steps, not "send brochure" again
        return ["Yes, book a demo class", f"What is covered in {one[0]['short']}?" if one else "What courses do you offer?",
                "Talk to our consultant"]
    if len(one) == 1 and (_OFFER_CALLBACK.search(reply) or (_COUNSELLOR.search(reply) and _FEE.search(reply))):
        # fee / consultant answer about one course: call back, demo, or the brochure
        return ["Yes, schedule a call back", "Book a free demo class", f"Send me the {one[0]['short']} brochure"]
    if len(one) == 1 and (_OFFER_BROCHURE.search(reply) or _OFFER_DEMO.search(reply)):
        # end of a course briefing: take the offer, or dig deeper
        return ["Yes, send the brochure", "Book a free demo class", f"What is covered in {one[0]['short']}?"]
    if _OFFER_BROCHURE.search(reply) and (one or getattr(conv, "course_id", None)):
        return ["Yes, send the brochure", "No, thanks"]
    if _OFFER_CONSULTANT.search(reply) or (_ABOUT_Q.search(user_text or "") and not _mentioned(reply)):
        # a company answer (about, founders, services, products, office, jobs): explore the rest of DhishaAI
        asked_l = (user_text or "").lower()
        pool = ["What courses do you offer?", "What services does DhishaAI offer?", "What products has DhishaAI built?",
                "Tell me about DhishaAI", "What jobs or internships are open?", "Where is your office?", "Talk to our consultant"]
        skip = re.compile(r"\b(service|product|about|founder|ceo|cto|cdo|team|job|career|internship|office|location|address|course)\w*", re.I)
        hit = {m.lower()[:4] for m in skip.findall(asked_l)}
        out = [q for q in pool if not any(h and h in q.lower() for h in hit)]
        if any(w in asked_l for w in ("founder", "ceo", "cto", "cdo", "team", "about")):
            out = [q for q in out if "about dhishaai" not in q.lower()]
        return out[:5]
    if _OFFER_DEMO.search(reply):
        return ["Yes, book a demo class", "No, thanks"]
    if _OFFER_CALLBACK.search(reply):
        return ["Yes, schedule a call back", "No, thanks"]
    courses = _mentioned(reply)
    focus = _focus_course(reply, user_text)
    if focus and re.match(r"\s*tell me about (the )?.+? course\b", (user_text or "").lower()):
        courses = [focus]                  # a briefing name-drops other courses; it is about this one
    if len(courses) >= 2 and not _INTEREST.search(user_text or "") and (_ASKED_COURSES.search(user_text or "") or _lists_courses(reply)):
        # they asked about courses, or Disha listed them one per line: one chip per course
        # every active course from the catalogue, always in the same order (not only the ones the reply happened to name)
        return [f"Tell me about {c['short']}" for c in _course_names()[:8]] + ["Which course suits me?"]
    if len(courses) >= 2:                    # courses merely mentioned (e.g. in the About answer): offer the list
        return ["What courses do you offer?", "Book a free demo class"]
    if len(courses) == 1:
        c = courses[0]["short"]
        out = [f"What is covered in {c}?", "Talk to our consultant", f"Send me the {c} brochure", "Book a free demo class"]
        asked = (user_text or "").lower()
        return [o for o in out if o.lower() not in asked][:4]
    if _COUNSELLOR.search(reply):
        return ["Schedule a call back", "Book a free demo class", "What courses do you offer?"]
    asked = (user_text or "").lower()
    return [s for s in START if s.lower() != asked.strip()][:5]


def _course_by_short(short: str) -> dict | None:
    return next((c for c in _course_names() if c["short"].lower() == short.lower()), None)


def _fit(text: str, limit: int) -> str:
    """Cut at a word boundary and never end on a dangling 'and' / comma."""
    t = re.sub(r"\s+", " ", text or "").strip()
    if len(t) <= limit:
        return t.rstrip(",;:- ")
    t = t[:limit].rsplit(" ", 1)[0]
    t = re.sub(r"[,;:\-\s]+(and|or|with|using|for|to|the|a|in)?$", "", t, flags=re.I)
    return t


def filter_done(sugg: list[str], done: dict | None, user_text: str = "") -> list[str]:
    """Drop suggestions for things already done in this conversation: a brochure that went out, a booked demo,
    a scheduled call back. No padding: fewer buttons is better than the same ones again."""
    if not done or not sugg:        # nothing to filter, or Disha is asking for a detail (name, number, time): no buttons
        return sugg
    from . import course_docs
    sent_names = {(course_docs.get(i) or {}).get("short_name", "").lower() for i in done.get("brochure", ())} | \
                 {(course_docs.get(i) or {}).get("name", "").lower() for i in done.get("brochure", ())}
    asked = (user_text or "").lower()
    out = []
    for s in sugg:
        low = s.lower()
        if low.startswith("yes, send") and done.get("brochure"):
            continue                        # "Yes, send the brochure" only right after an offer; "Send brochure" stays available
        if low.startswith("what is covered") and (low == asked or done.get("covered")):
            continue
        if "demo" in low and done.get("booked"):
            # a demo is booked: no generic demo button; a demo for a DIFFERENT course (from a briefing) is still fine
            short = low.replace("yes, book a demo for ", "").strip() if low.startswith("yes, book a demo for ") else ""
            booked_names = {b for b in done.get("booked_courses", ()) if b}
            if not short or any(short == b or short in b or b in short for b in booked_names) or not booked_names:
                continue
        if ("call back" in low or "call me back" in low) and done.get("callback"):
            continue
        out.append(s)
    return out


WEBSITE_ASK = "Visit our website"

# Things worth exploring beyond the course being discussed. Shown ONLY when the conversation reaches a natural end
# ("Anything else I can help you with?") or on a generic reply, never under an answer that is still mid-topic.
# id = the question sent back when tapped.
EXPLORE = [
    {"id": "What courses do you offer?", "title": "Our courses", "description": "See the full list", "section": "Explore DhishaAI"},
    {"id": WEBSITE_ASK, "title": "Visit our website", "description": "Open dhishaai.com", "section": "Explore DhishaAI"},
    {"id": "What jobs or internships are open at DhishaAI?", "title": "Jobs & internships", "description": "Openings and how to apply", "section": "Explore DhishaAI"},
    {"id": "What services does DhishaAI offer?", "title": "Our services", "description": "Consulting, training, products", "section": "Explore DhishaAI"},
    {"id": "What products has DhishaAI built?", "title": "Our products", "description": "TimeLens, LMS and more", "section": "Explore DhishaAI"},
    {"id": "Tell me about DhishaAI: who you are, since when, your founders, and your clients", "title": "About DhishaAI", "description": "Who we are, founders, clients", "section": "Explore DhishaAI"},
    {"id": "Where is your office?", "title": "Office location", "description": "Address and map", "section": "Explore DhishaAI"},
    {"id": "Which course suits me?", "title": "Suggest a course", "description": "3 quick questions", "section": "Explore DhishaAI"},
]
_ABOUT_Q = re.compile(r"\b(about dhisha|services?|products?|jobs?|careers?|internships?|founders?|clients?|website|office|location|address)\b", re.I)
_HELLO = re.compile(r"^\W*(hello|hi|hey|good (morning|afternoon|evening))\b.{0,80}\bhow can i help\b", re.I | re.S)
_WRAPUP = re.compile(r"\b(anything else|something else i can|else i can help|is there anything|any other (question|help)|happy to help with anything)\b", re.I)
_INTEREST = re.compile(r"\b(interested in|want to (learn|become|do|study)|i want|looking for|i like|my interest|i prefer|i am into|i'm into)\b", re.I)
_RECOMMEND = re.compile(r"\b(i (would )?recommend|i suggest|(would )?suits? you|best suited|right fit|good fit|ideal for you|best (fit|option|choice) for you|"
                        r"is (the )?(right|ideal|best|good) (course|fit|choice) for you|go for the|"
                        r"shall i book a free demo class for .{3,60}?,? or would you like to see (the )?other courses)\b", re.I)
_OTHER_COURSES = "Show me the other courses"
_BRIEFING = re.compile(r"\bwhat it is\b.*\bwho it is for\b", re.I | re.S)   # the structured course briefing
_SUGGESTED_LINE = re.compile(r"shall i book a free demo class for (.{3,60}?),? or would you like to see (?:the )?other courses", re.I)
_CHOICE_Q = re.compile(r"(?:[:\-]\s*|\b(?:for example|e\.g\.|such as|prefer|choose|pick|interested in|looking for|would you like|do you want)\b,?\s+)"
                       r"([^:?\n]{6,160}?)\s*\?\s*$", re.I | re.M)
_NOT_A_CHOICE = re.compile(r"^\W*(would you like (me )?to|do you want (me )?to|shall i|can i|may i|could i|should i)\b|"
                           r"\bor (book|send|schedule|arrange|talk|see|know)\b", re.I)
_CONFIRMED = re.compile(r"\b(is|are) (now )?confirmed\b|\bbooking (is )?confirmed\b", re.I)


def _choices(reply: str) -> list[str]:
    """When Disha asks a question with the answers in it ("weekday or weekend?", "goal: job, career switch, skill
    upgrade or something else?"), those answers become the buttons / rows."""
    if not reply:
        return []
    lines = [ln.strip() for ln in reply.strip().splitlines() if ln.strip()]
    if not lines or "?" not in lines[-1]:
        return []
    q = lines[-1][lines[-1].rfind(". ") + 2:] if ". " in lines[-1] else lines[-1]     # the question sentence only
    if _NOT_A_CHOICE.search(q):          # an offer ("would you like me to ... or ..."), not a pick-one question
        return []
    m = _CHOICE_Q.search(q)
    if not m:
        return []
    parts = [p.strip(" .,;") for p in re.split(r",|\bor\b|/|;", m.group(1).strip())]
    parts = [re.sub(r"^(a|an|the)\s+", "", p, flags=re.I) for p in parts if p]
    noun = re.compile(r"\s+(classes|class|batches|batch|sessions|session|mode|options?|timings?|slots?)$", re.I)
    if len(parts) == 2 and bool(noun.search(parts[0])) != bool(noun.search(parts[1])):
        parts = [noun.sub("", p) for p in parts]                          # "weekday or weekend classes" -> Weekday / Weekend
    parts = [p for p in parts if 2 <= len(p) <= 24 and len(p.split()) <= 4]
    parts = [p[0].upper() + p[1:] for p in parts]
    if len(parts) < 2 or len(parts) > 8:
        return []
    return parts[:8]


def _focus_course(reply: str, user_text: str) -> dict | None:
    """The one course a reply is about: the course named in the tapped picker row ("Tell me about the X course"),
    else the course in the reply's first line (the briefing heading), else the only course mentioned at all.
    A briefing often name-drops other courses' aliases ("analytics", "machine learning", "Excel"), so counting
    every mention would wrongly look like a course list."""
    m = re.match(r"\s*tell me about (the )?(.+?) course\b", user_text or "", re.I)
    if m:
        hit = _mentioned(m.group(2))
        if len(hit) == 1:
            return hit[0]
    first = _COMPANY.sub(" ", (reply or "").strip().splitlines()[0] if (reply or "").strip() else "").lower()
    hit = [c for c in _course_names() if c["name"].lower() in first or c["short"].lower() in first]   # heading: full name only
    if len(hit) == 1:
        return hit[0]
    hit = _mentioned(reply or "")
    return hit[0] if len(hit) == 1 else None


_ASKS_FREE_TEXT = re.compile(r"\b(what|which|choose|pick|share|tell me|give me|let me know|provide|specify)\b[^?]{0,60}\b(time|date|day|slot|name|number)\b[^?]{0,40}\?", re.I)


def _rotate(rows: list[dict], recent: set[str], n: int) -> list[dict]:
    """Prefer rows not shown in the last menus; fill up with the rest."""
    fresh = [r for r in rows if r["id"] not in recent]
    seen = [r for r in rows if r["id"] in recent]
    return (fresh + seen)[:n]


def picker_rows(done: dict | None = None, exclude_briefed: bool = False) -> list[dict]:
    """The course picker rows (every active course + 'Suggest a course'), optionally without courses already
    explained in this conversation."""
    rows = _rows([f"Tell me about {c['short']}" for c in _course_names()[:8]] + ["Which course suits me?"])
    if exclude_briefed and (done or {}).get("briefed"):
        from . import course_docs
        seen = {(course_docs.get(i) or {}).get("name", "").lower() for i in done["briefed"]}
        rows = [r for r in rows if not any(n and n in r["id"].lower() for n in seen)]
    return rows[:10]


def explore_rows(user_text: str, recent: set[str] | None = None, n: int = 6, done: dict | None = None) -> list[dict]:
    """The 'Explore DhishaAI' menu: 'Our courses' first, the rest rotated between replies. Rows already used in this
    conversation (the website link once opened) are left out."""
    asked = (user_text or "").lower()
    rows = [r for r in EXPLORE if r["id"].lower() != asked and not (_ABOUT_Q.search(asked) and r["title"].lower() in asked)]
    if (done or {}).get("website"):
        rows = [r for r in rows if r["id"] != WEBSITE_ASK]
    pinned = [r for r in rows if r["id"] == "What courses do you offer?"]
    rest = [r for r in rows if r not in pinned]
    return [dict(r) for r in pinned + _rotate(rest, recent or set(), n - len(pinned))]


def options(reply: str | None, user_text: str, conv, done: dict | None = None, recent: set[str] | None = None) -> list[dict]:
    """WhatsApp interactive options: {id: what gets sent back as the person's message, title: button/row label,
    description: one short line (lists only), section (lists only)}.
    - a confirmation -> Yes / No
    - a question that lists its answers ("weekday or weekend?") -> those answers
    - asking for a free-text detail (name, number, date) -> nothing
    - "which course?" -> the course picker
    - a recommendation -> book a demo for it / see the other courses
    - an answer mid-topic -> only follow-ups about that topic (at most 3)
    - the end of the conversation ("Anything else I can help you with?") or a generic reply -> Explore DhishaAI
    Things already done (brochure sent, demo booked, call back scheduled) never come back as options."""
    recent = recent or set()
    asked = (user_text or "").lower()
    reply = reply or ""
    sugg = filter_done(suggestions(reply, user_text, conv), done, user_text)
    if sugg and sugg[0].startswith(("Yes, confirm", "Yes, change it")):
        return _rows(sugg[:2])
    focus = _focus_course(reply, user_text)
    rec = _SUGGESTED_LINE.search(reply)
    tapped_course = bool(re.match(r"\s*tell me about (the )?.+? course\b", asked)) and bool(_mentioned(asked))
    briefing = bool(focus) and bool(_BRIEFING.search(reply) or tapped_course)
    picked = _mentioned(rec.group(1)) if rec else ([focus] if focus and (briefing or _RECOMMEND.search(reply) or _INTEREST.search(asked)) else [])
    if len(picked) == 1:                   # a course briefing or recommendation (a booked demo drops its button)
        c = picked[0]
        just_sent = bool(_SENT_BROCHURE.search(reply)) or "brochure" in asked      # the PDF is right above: no "Send brochure"
        # the same four for every course; a demo already booked is handled in the conversation (Disha knows the bookings)
        rows = _rows([f"Yes, book a demo for {c['short']}"] + ([] if just_sent else [f"Send me the {c['short']} brochure"]) +
                     ["Talk to our consultant", _OTHER_COURSES])
        for r in rows:
            r["section"] = "About this course"
        return rows[:4]
    if sugg and sugg[0].startswith("Tell me about ") and not briefing:
        rows = _rows(sugg)                 # the course picker: every course, same order, nothing else
        if asked.strip() == _OTHER_COURSES.lower() and (done or {}).get("briefed"):
            from . import course_docs      # "Other courses": leave out the ones already explained in this chat
            seen = {(course_docs.get(i) or {}).get("name", "").lower() for i in done["briefed"]}
            rows = [r for r in rows if not any(n and n in r["id"].lower() for n in seen)]
        return rows[:10]
    courses_now = _mentioned(reply)
    choices = _choices(reply)
    if choices:                            # the answers are in the question: tap one
        return [{"id": c, "title": c[:24], "description": ""} for c in choices][:10]
    if (_ABOUT_Q.search(asked) or _OFFER_CONSULTANT.search(reply)) and not tapped_course and not _BRIEFING.search(reply) \
            and "?" not in reply.strip().splitlines()[-1].replace("Anything else I can help you with?", ""):
        return explore_rows(user_text, recent, done=done)      # a company answer (services, office, products, about...): the full menu
    last = reply.strip().splitlines()[-1] if reply.strip() else ""
    if _ASKS_FREE_TEXT.search(last) and not _NOT_A_CHOICE.search(last):
        return []                          # "which time / what date / your name?": they type the answer
    if focus and re.match(r"\s*(what is covered|fees? for|tell me more about|send me the)", asked):
        # a follow-up about one course ("what is covered", fees): stay on that course - consultant, brochure, demo
        c = focus["short"]
        pool = filter_done([f"What is covered in {c}?", "Talk to our consultant", f"Send me the {c} brochure",
                            "Book a free demo class", "Schedule a call back"], done, user_text)
        rows = _rotate(_rows([x for x in pool if x.lower() != asked]), recent, 3)
        for r in rows:
            r.pop("section", None)
        return rows
    if _SENT_BROCHURE.search(reply) and focus:      # brochure just sent, no closing question: next steps for that course
        rows = _rows([f"Yes, book a demo for {focus['short']}", "Talk to our consultant", _OTHER_COURSES])
        for r in rows:
            r.pop("section", None)
        return rows[:3]
    if _WRAPUP.search(reply) or _CONFIRMED.search(reply) or _HELLO.match(reply):
        return explore_rows(user_text, recent, done=done)      # a greeting or a natural end: open the wider menu

    fallback = filter_done([x for x in START if x.lower() != asked.strip()][:5], done, user_text)
    if not sugg or sugg == fallback:
        return []                          # Disha asked for a detail, or nothing specific to follow up: let them type
    if sugg[0] == "Schedule a call back":
        sugg = sugg[1:]                    # the consultant's number was just given; "call back" is in the text
    offered = bool(_OFFER_CALLBACK.search(reply) or _OFFER_BROCHURE.search(reply) or _OFFER_DEMO.search(reply))
    if len(courses_now) == 1 and not _SENT_BROCHURE.search(reply) and not offered:
        # an answer about one course: follow-ups about it, rotated so the same trio does not come back every time
        c = courses_now[0]["short"]
        pool = filter_done([f"What is covered in {c}?", f"Send me the {c} brochure", "Book a free demo class",
                            "Talk to our consultant", "Schedule a call back"], done, user_text)
        pool = [x for x in pool if x.lower() != asked]
        sugg = pool or sugg
    rows = _rotate(_rows(sugg), recent, 3)
    for r in rows:
        r.pop("section", None)
    return rows


def _rows(sugg: list[str]) -> list[dict]:
    out = []
    for s in sugg:
        if s.startswith("Tell me about "):
            short = s[len("Tell me about "):]
            c = _course_by_short(short)
            from . import course_docs
            full = course_docs.get(next((x["id"] for x in course_docs.courses() if (x.get("short_name") or x["name"]) == short), "")) or {}
            dur = full.get("duration", "")
            line = full.get("tagline") or _fit(full.get("summary") or "", 72 - len(dur) - 3)
            desc = _fit(" - ".join(x for x in [dur, line] if x), 72)
            out.append({"id": COURSE_ASK.format(name=full.get("name") or short), "title": short[:24], "description": desc})
        elif s.startswith("What is covered in "):
            out.append({"id": s, "title": "What is covered", "description": "Modules and topics"})
        elif s.startswith("Fees for "):
            out.append({"id": s, "title": "Fees", "description": ""})
        elif s.startswith("Send me the "):
            out.append({"id": s, "title": "Send brochure", "description": "PDF on WhatsApp"})
        elif s == _OTHER_COURSES:
            out.append({"id": s, "title": "Other courses", "description": ""})
        elif s == "Talk to our consultant":
            out.append({"id": s, "title": "Talk to consultant", "description": "Fees, batches and timings"})
        elif s == "Yes, book a demo class" or s.startswith("Yes, book a demo for"):
            out.append({"id": s, "title": "Yes, book a demo", "description": "Free demo class"})
        else:
            out.append({"id": s, "title": _SHORT.get(s, s)[:24], "description": ""})
    return out
