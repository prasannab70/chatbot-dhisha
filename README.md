# Dhisha API

The backend of Dhisha, DhishaAI's AI receptionist: one FastAPI service that answers the website chat, WhatsApp,
phone calls and the "Talk to Dhisha AI" voice page (both through LiveKit), books demos and counselling, schedules and
places call backs, and stores everything in MySQL. Company facts come from dhishaai.com itself (read automatically);
every lead and booking is also pushed into the DhishaAI Admin Portal as an enquiry.

```
Website chat (dhishaai.com PHP -> POST /web/chat, GET /web/messages) ─┐
WhatsApp +91 80655 39797 (Meta Cloud API)                              ├─>  Dhisha API  ─>  MySQL `disha` database (same server as the LMS)
Phone +91 80655 39797 (Plivo SIP trunk -> LiveKit India -> worker)     │        │
"Talk to Dhisha AI" page (/disha/, LiveKit WebRTC)                     ─┘        └─>  Admin Portal (enquiries, follow-ups)
```

The service runs on the LMS server (API + voice worker as two systemd services, folder `/opt/dhisha/dhisha-api`) and
shares its MySQL; the website only makes the two HTTP calls.

**For the PHP front end and the admin side:** `docs/api-for-frontend-and-admin.md` lists every call.

## How a message is handled

1. **FastAPI receives it** (`app/routers/whatsapp.py`, `POST /web/chat`, or the voice worker for calls) and runs the
   fast checks: duplicate Meta delivery, message older than `WA_MAX_MESSAGE_AGE_MINUTES`, the consultant's own number,
   a plain greeting or thank-you (answered instantly, no model call), a tapped menu row that has a fixed answer
   ("Other courses", "Visit our website").
2. **Answer cache**: a factual question already answered (course briefings, services, founders, office...) comes back
   word for word in well under a second (`app/answer_cache.py`). The most-tapped questions are **pre-answered** at
   start-up and again whenever the website, the course file or the prompt changes (`app/warmup.py`).
3. **The model** (`app/agent.py`): the instructions in `app/prompt.py` + the matching website and course facts + the
   recent history (24 messages / `HISTORY_HOURS`) + a *current context* block (date and time, caller's name and number,
   the caller's **upcoming bookings**, what was already done in this chat). Static parts come first so OpenAI's prompt
   caching applies; dynamic parts last. Temperature 0.
4. **Tools** (`app/tools.py`): courses, company info, free slots, `book_slot`, `my_bookings`, `send_brochure`,
   `send_directions`, `create_callback`, `handoff`, `save_caller`. The model decides; FastAPI executes and feeds the
   result back for the final wording.
5. **Reply**: tidied (capital after each bold label, full stops, "a, b and c"), reshaped into points if the model
   produced a wall of text, then sent with the right **buttons / list** for the channel (`app/quick_replies.py`). Every
   turn logs `prompt … ms, model … s, tool calls, ~tokens` and `think … s, send … s`.

## What Dhisha does

**Answers, from DhishaAI's own information only**
- Courses: the list (tap-to-pick), then a structured briefing of the chosen course (*What it is / Who it is for /
  You will learn / After the course / Duration*), what is covered, which course fits an interest (machine learning →
  Data Science, AI agents → Agentic AI, SQL/Power BI → Data Analytics, Excel → Excel Pro+). Fees are never quoted
  (`QUOTE_FEES=false`): the consultant's number is given and a call back offered.
- The company: who we are and since when, **all founders with roles**, services, products (TimeLens, LMS), industries,
  **clients**, testimonials, careers and job openings, contact details and directions (from the live website copy).
- Anything else (maths, general knowledge, other companies) is politely refused.

**Does things**
- Books a **free demo class** or a **counselling session**: free slots, details read back, booked only on a clear
  "yes", WhatsApp confirmation (plain message inside the 24-hour window, template `booking_confirmed` otherwise),
  then about an hour before: a WhatsApp reminder **and a reminder call** placed by Dhisha herself.
- Knows the caller's **existing bookings** (`my_bookings`, also injected into every prompt), so "which demo did I
  book?" is answered and the same slot is not booked twice; a changed booking replaces the old one.
- Sends the **course brochure** (PDF on WhatsApp, link on the website) - again whenever asked, never "already sent".
  From a call or to another number Dhisha greets first, then sends; outside Meta's 24-hour window the approved
  template `brochure_share` is used (`office_directions` for directions). Meta's delivery statuses land in
  `message_log.status` (`delivered`, `read`, `fail:131047`), and a dropped brochure is re-sent once as the template.
- **Call backs**: `create_callback` at the asked time (the tool, not the model, checks the clock and the calling
  window `CALLBACK_CALL_HOURS`; 15-minute grid, `CALLBACK_GAP_MINUTES`). A new request from the same number
  **replaces** the pending one. At the time Dhisha calls the person, says who they wanted to talk to and connects the
  consultant; no answer → retry after `CALLBACK_RETRY_MINUTES`, up to `CALLBACK_MAX_ATTEMPTS`. The consultant gets
  every request on WhatsApp with *Yes, I will call / No, not available* buttons; her answer reaches the student.
  Table `callbacks` (`kind` = callback | reminder); `GET /console/callbacks`.
- **One consultant** (`CONSULTANT_PHONE`, default +91 98860 96090): no counsellor names or roles anywhere; "talk to
  someone" gives this number and availability; phone calls transfer to it; chats are never handed over.
- **Website chat**: `GET /web/greeting` for the opener; every reply carries `suggestions` shown as chips.
- **WhatsApp menus** (`app/quick_replies.py`): greeting and every wrap-up ("Anything else I can help you with?")
  → the *Explore DhishaAI* list (Our courses first, then website, jobs, services, products, about, office, rotated);
  *Our courses* → fixed picker of every course; a course briefing → *Yes, book a demo / Send brochure / Talk to
  consultant / Other courses*; *Other courses* → the picker minus courses already explained in this visit; a question
  with its answers in it ("weekday or weekend?") → those answers as buttons; a confirmation → *Yes / No*; a request for
  a name, number, date or time → no buttons. Blue ticks and "typing…" appear while the model works.
- **WhatsApp welcome**: `POST /admin/whatsapp-setup` once switches on Meta's welcome event + starter prompts.
- Captures the person's **name and phone number** once and reuses them.

**On the phone, in addition**
- Understands spoken digits and misheard "DhishaAI"; reads numbers back digit by digit.
- Slow answer: says "one moment, let me check" as its own utterance right away (`CALL_CHECKING_SECONDS`), the answer
  follows as soon as it is ready.
- Ends politely on "thanks, that's all"; transfers to the consultant; places outbound calls (call backs, reminders).

**Keeps records**
- Every conversation, message, lead, booking, call back and WhatsApp send (with Meta's message id and delivery status)
  in MySQL; the admin side reads them as JSON or CSV (`/console/*`).
- Every lead, booking, brochure request and call back is also an **enquiry in the Admin Portal** (`app/lms.py`).

## Run it locally (Windows)

1. `.env`: `copy .env.example .env` and fill in at least

       DATABASE_URL=mysql+pymysql://USER:PASSWORD@HOST:3306/DATABASE?charset=utf8mb4    # the company's MySQL
       LLM_PROVIDER=openai          # and its key (OPENAI_API_KEY / GROQ_API_KEY / ANTHROPIC_API_KEY)
       CONSOLE_TOKEN=...            # token for the data and admin endpoints
       SITE_KEY=...                 # key the PHP chat front end sends
       PUBLIC_BASE_URL=https://...  # the address Meta downloads brochures from (ngrok while testing)

   Optional: `LIVEKIT_*`, `DEEPGRAM_API_KEY` for calls and the voice page, `WA_*` for WhatsApp, `LMS_*` for the
   Admin Portal. Without MySQL for a moment: `DATABASE_URL=sqlite:///./local-test.db` plus `ALLOW_LOCAL_TEST_DB=true`.

2. Create the database once with `sql/schema.sql`, or create an empty database and user: the API creates and
   migrates its tables on start.

3. Python 3.11+ (the venv lives one level up, `..\venv`):

       ..\venv\Scripts\activate
       pip install -r requirements.txt
       uvicorn app.main:app --reload --port 8000            # terminal 1
       python -m app.voice_worker dev                       # terminal 2, for calls (restart it after every code change)

   First start: tables created, consultant row and demo slots seeded, dhishaai.com read, common answers pre-warmed.

4. Check it: `http://localhost:8000/health` shows `prompt_version` and `quick_replies_version` (which code is live),
   `/docs` lists every endpoint, `/admin/options-preview?reply=...&text=...` shows which buttons a reply would get,
   `/test-chat/` is the local visitor chat (not deployed), `/disha/` the voice page.

5. For WhatsApp and the website widget from a laptop: `ngrok http 8000` and put that address in `PUBLIC_BASE_URL`
   and the Meta webhook. Voice does not need ngrok.

## Deploy on the server

`deploy/README.md`: on the LMS server (Ubuntu, India) the code lives in `/opt/dhisha/dhisha-api`;
`deploy/dhisha-api.service` (uvicorn) and `deploy/dhisha-voice.service` (LiveKit worker) run under systemd;
`deploy/Caddyfile` exposes `https://dhisha.dhishaai.com` (HTTPS, `/admin/*` only from the server or the office IP,
`/test-chat/*` blocked, brochures cached). Then point the Meta webhook, `PUBLIC_BASE_URL` and the website PHP at that
address; LiveKit and Plivo stay as they are. `static/` is not in git: copy `static/dhisha-voice/` to the server with
the code (the voice page) - `static/test-chat/` is for laptops only.

## Website knowledge (automatic)

`app/site_refresh.py` reads `WEBSITE_URL` on start and every `WEBSITE_REFRESH_HOURS` (default 6): every page in the
sitemap plus `WEBSITE_PAGES`, saved to `data/website_kb.json`. Company questions are answered only from that copy;
`get_company_info` always adds the *who we are*, *all founders* and *clients* sections to an about-the-company
question. `POST /admin/refresh-website` refreshes now; `GET /admin/website-page?url=` shows what was read from a page.

## Courses, syllabus and brochures

`data/courses/courses.json` is the official list (duration, who it suits, modules, `short_name`, `aliases`,
`tagline` for the WhatsApp picker, brochure file) and `data/courses/brochures/` the PDFs. Edit the JSON or replace a
PDF and Dhisha picks it up within a minute (`POST /admin/refresh-courses` to apply now). Excel Pro+ is a 2-day bootcamp.

## Choosing the model (LLM_PROVIDER in .env)

| Provider | Cost | Setup |
| --- | --- | --- |
| `openai` | paid | `gpt-4.1-mini` is the default (2–4 s per model turn; prompt caching keeps the static prefix cheap). |
| `groq` | free tier | sub-second replies; `LLM_MODE=hybrid` routes simple turns to Groq and tool turns to OpenAI. |
| `anthropic` | paid credits | key from console.anthropic.com. |
| `ollama` | free, local | only with an NVIDIA GPU. |

A bigger model is slower, not faster. Speed comes from the fast paths above (instant greetings, pre-answered
questions, keep-alive connections, prompt caching), not from the model size.

## Connect WhatsApp (Meta Cloud API)
1. developers.facebook.com → app → WhatsApp → API Setup: **Phone number ID** → `WA_PHONE_NUMBER_ID`, a permanent
   system-user token → `WA_TOKEN`.
2. HTTPS address: `https://dhisha.dhishaai.com` (Caddy) or `ngrok http 8000` while testing; `PUBLIC_BASE_URL` = that.
3. Webhook `https://<host>/webhooks/whatsapp`, verify token `WA_VERIFY_TOKEN`, subscribe to **messages** (delivery
   statuses arrive on the same subscription), and link the app to the account once
   (`POST /<WABA_ID>/subscribed_apps`).
4. Templates in WhatsApp Manager (Utility, English): `booking_confirmed` (5 params), `appointment_reminder` (4),
   `brochure_share` (document header + 2 params), `office_directions`, `counsellor_alert` (6). Names and language
   must match `.env` exactly; a missing or unapproved template shows as `WA send failed … code 132001` in the log.
   Messages to someone who wrote in the last 24 h need no template.
5. `POST /admin/whatsapp-setup` for the welcome message; switch the app to Live for the public.
The log shows one line per event (`WA webhook: message:text <- 91…`, `WA accepted document to 91…`,
`WA message to 91… not delivered: 131047`).

## Voice: phone calls and the "Talk to Dhisha AI" page (LiveKit)
LiveKit Cloud (India) carries the call (SIP from Plivo, WebRTC from the browser); speech-to-text and text-to-speech
run on your own Deepgram key (`DEEPGRAM_API_KEY`, `VOICE_TTS_MODEL=deepgram/aura-2`, `VOICE_STT_LANGUAGE=en`), so
LiveKit's inference quota is not used. The **voice worker** (`app/voice_worker.py`, agent name `disha`) is a second
process; every sentence goes through `app/voice_turn.py` → `app/agent.py`, the same code as chat and WhatsApp.
`VOICE_AGENT_NAME` must be `disha` (the dispatch rule). Set-up and costs: `../docs/livekit-setup.md`.

## Phone line: Plivo or Exotel
`PHONE_PROVIDER` picks the outgoing number; `LIVEKIT_SIP_TRUNK_ID` in `.env`. `POST /phone/call` makes Dhisha call
someone. Indian numbers must use LiveKit's India endpoint (TRAI). Details: `../docs/phone-lines-plivo-exotel.md`.

## Layout
    app/main.py            FastAPI app: /web/*, /admin/*, /health, start-up (tables, seed, refresh, warm-up)
    app/agent.py           the tool-calling loop, history, done-actions, reply tidy-up, brochure guard
    app/prompt.py          Dhisha's instructions + tool definitions (PROMPT_VERSION keys the answer cache)
    app/tools.py           the tools (courses, slots, book_slot, my_bookings, brochures, directions, callbacks, handoff)
    app/quick_replies.py   website chips and WhatsApp buttons / lists for every kind of reply (VERSION in /health)
    app/knowledge.py       topic routing over the website copy for company questions
    app/site_refresh.py    reads dhishaai.com into data/website_kb.json
    app/answer_cache.py    one fixed answer per factual question;  app/warmup.py pre-answers the common ones
    app/whatsapp.py        Meta Cloud API: text, document, buttons, lists, link button, templates, typing, statuses
    app/notify.py          WhatsApp briefs and Yes/No call-back approval for the consultant
    app/callbacks.py       call backs and reminder calls Dhisha places herself (scheduler job)
    app/scheduler.py       reminders, website refresh, course watch, call backs, portal sync, warm-up
    app/db.py              SQLAlchemy models + light migrations;  sql/schema.sql the same as DDL
    app/lms.py             Admin Portal sync;  app/public_url.py  public address for brochure links
    app/voice_turn.py      what Dhisha says on a call;  app/voice_worker.py  the LiveKit agent
    app/routers/           console (data + CSV), whatsapp (webhook), voice (tokens), phone (line, outgoing calls)
    data/courses/          courses.json + brochures/*.pdf;  data/*.json, data/public_url.txt are generated (ignored)
    static/                dhisha-voice/ (voice page) and test-chat/ (local only) - not in git
    deploy/                Caddyfile, systemd units, server set-up guide
    docs/                  api-for-frontend-and-admin.md; ../docs: LiveKit and phone-line set-up

## Guardrails built in
- No booking or brochure without a contact number the caller gave; `book_slot` re-checks the slot at write time.
- Dhisha never claims a brochure was sent unless the tool confirmed it (a claim without the tool triggers the send).
- The clock, the calling window and existing bookings are checked by tools and the context block, never guessed.
- Phone-call transfer only: chats are never handed over.
- Tool errors go back to the model as text; unexpected exceptions are logged and the caller is offered the consultant.
