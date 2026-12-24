# Disha — AI Receptionist for DhishaAI Complete Analytics

Disha is the AI receptionist for **DhishaAI Complete Analytics**. She answers the website chat, WhatsApp and
phone calls on **+91 80655 39797**, books demo classes and counselling, sends brochures, calls people back, and
stores every conversation and lead in MySQL for the admin side. One backend serves every channel. Company facts
come from dhishaai.com itself and refresh automatically; courses and fees come from one editable file.

```
dhishaai.com (WordPress / PHP page)   ──> POST /web/chat, GET /web/messages ┐
WhatsApp +91 80655 39797 (Meta Cloud API) ──> /webhooks/whatsapp           ├─> Disha API (FastAPI, Python)
Phone +91 80655 39797 (Plivo SIP trunk -> LiveKit India) ─┐                 │        │
"Talk to Disha AI" page (/disha/, WebRTC -> LiveKit)      ─┴─> voice worker ┘        ├─> MySQL (on the LMS server: `disha` database)
                                                                                      └─> DhishaAI Admin Portal (enquiries, follow-ups)
```

The website only needs the two HTTP calls. The Python service (API + voice worker) runs on the LMS server next to the
admin portal and shares its MySQL; WhatsApp and phone traffic reach the same service.

---

## Table of contents

1. [Features](#features)
2. [Tech stack](#tech-stack)
3. [Project structure](#project-structure)
4. [Prerequisites](#prerequisites)
5. [Installation](#installation)
6. [Configuration](#configuration)
7. [Running the project](#running-the-project)
8. [Checking it works](#checking-it-works)
9. [Courses, fees, syllabus and brochures](#courses-fees-syllabus-and-brochures)
10. [Connecting the channels](#connecting-the-channels)
11. [API for the front end and the admin side](#api-for-the-front-end-and-the-admin-side)
12. [Deployment](#deployment)
13. [Troubleshooting](#troubleshooting)

---

## Features

**Answers, from DhishaAI's own information only**
- Courses: names first, then what the chosen course covers, duration, who it suits; the fee ("Rs 27,000 plus 18% GST,
  Rs 31,860 in total") only when asked. Syllabi, fees and brochures come from `data/courses/courses.json` + PDFs.
- The company: founders and leadership, vision and values, services, products, industries, clients,
  testimonials, careers and job openings, contact details and directions to the office.
- Career guidance that helps a caller choose a course.
- Anything unrelated to DhishaAI (maths, general knowledge, coding, other companies) is politely refused.

**Does things**
- Books a free **demo class** or a **counselling session**: free slots, details read back, booked only on a clear
  "yes", confirmation on WhatsApp, reminder before the slot.
- Sends the course **brochure**: as a PDF on WhatsApp, as a download link in the website chat.
- **Callbacks**: when no counsellor is free she asks "what time would be best for us to call you back?", confirms the
  number, and **calls the person herself at that time** (retries once if unanswered; only between 9 AM and 8 PM).
- **Counsellor contact**: on chat and WhatsApp she says whether the counsellor is free right now, gives their
  number to call or WhatsApp, and offers to schedule a call back (no counsellor ever chats through Disha); on a
  phone call she transfers the call to a counsellor who is online.
- **Website chat**: opens with a greeting (`GET /web/greeting`) and shows tap-to-ask buttons after every reply
  (`suggestions` in the `POST /web/chat` response).
- Remembers the person's **name and number** within a conversation.

**Keeps records**
- Every conversation, message, lead, booking, callback and WhatsApp send is stored in MySQL; the admin side reads
  them as JSON or downloads any table as **CSV**.
- Every lead, booking, brochure request and callback is also created as an **enquiry in the DhishaAI Admin Portal**.

**On the phone**
- Understands numbers said in words and reads them back digit by digit; understands the company name however it
  is misheard; says "one moment, let me check" on slow lookups; ends the call politely on "no, that's all".
- Can **call people** (callbacks, demo reminders) from the company's Plivo or Exotel number.

**Always**
- Company knowledge refreshes itself from dhishaai.com every few hours (new pages picked up via the sitemap).
- **Same question, same answer**: the first answer to a factual question is kept and replayed word for word, whatever
  the phrasing ("what courses do you have" = "tell me your courses"). Bookings and personal replies are never kept;
  the memory clears itself when website or course data changes (`GET /admin/answers`, `POST /admin/clear-answers`).
- Temperature 0 on every model; a fast provider (Groq) can be used for phone calls while chat uses OpenAI.
- Rate limits per visitor and per IP on the website chat; secrets never leave the server.

---

## Tech stack

| Layer | Used |
| --- | --- |
| Language | Python 3.11+ |
| Backend | FastAPI, Uvicorn, Pydantic (settings and request models), APScheduler (reminders, website refresh, portal sync) |
| Database | MySQL 8 via SQLAlchemy 2 + PyMySQL (`disha-api/sql/schema.sql`) |
| AI models | Groq (`llama-3.3-70b-versatile`), OpenAI (`gpt-4o-mini`), Anthropic Claude (`claude-haiku-5-5`) or local Ollama (`llama3.1:8b`); single or hybrid mode |
| Voice | LiveKit Cloud (India region) carries calls and runs speech-to-text / text-to-speech (LiveKit Inference: Deepgram, Cartesia…); `livekit-agents` worker in Python; `livekit-client` in the browser page; Plivo or Exotel for the Indian phone number |
| WhatsApp | Meta WhatsApp Cloud API |
| Website front end | PHP (WordPress plugin: `wordpress/`) or any PHP page calling the API; plain HTML/CSS/JS, no framework |
| Admin side | DhishaAI Admin Portal (Node.js, separate repository) fed through its API; CSV/JSON endpoints for any other admin page |
| HTTP client / parsing | httpx, Python's `html.parser` (website knowledge) |
| Deployment | Ubuntu, Caddy (automatic HTTPS), systemd |

---

## Project structure

```
aichatbot/
├── README.md                      this file
├── disha-api/                     the backend
│   ├── app/
│   │   ├── main.py                FastAPI app, /web/chat, /agent/*, /admin/*, startup (tables, seed, refresh)
│   │   ├── agent.py               the tool-calling loop over Groq / OpenAI / Claude / Ollama (hybrid routing)
│   │   ├── prompt.py              Disha's instructions and tool definitions
│   │   ├── tools.py               courses, slots, bookings, brochures, callbacks, handoff
│   │   ├── knowledge.py           website programmes and topic routing for company questions
│   │   ├── site_refresh.py        reads dhishaai.com (sitemap + pages) into data/website_kb.json
│   │   ├── db.py                  SQLAlchemy models (MySQL)
│   │   ├── lms.py                 pushes leads / bookings / callbacks into the Admin Portal
│   │   ├── speech.py              spoken numbers, misheard company name, text → speakable
│   │   ├── phone_line.py          Plivo / Exotel line selection
│   │   ├── whatsapp.py            Meta Cloud API send + webhook parsing
│   │   ├── scheduler.py           timed jobs
│   │   ├── course_docs.py         course catalogue: fees, syllabus, brochures (data/courses/)
│   │   ├── voice_turn.py          what Disha says on a call (greeting, fillers, bye, digits, transfer)
│   │   ├── voice_worker.py        LiveKit agent "disha" — phone and browser calls (second process)
│   │   ├── callbacks.py           callbacks Disha places herself at the time the caller chose
│   │   ├── answer_cache.py        one fixed answer per factual question
│   │   ├── public_url.py          the API's public address (brochure links), from .env or learned from traffic
│   │   └── routers/               console (data + CSV), voice (browser tokens), phone (outgoing calls, line switch), whatsapp, tools
│   ├── static/disha-voice/        "Talk to Disha AI" page
│   ├── static/test-chat/          test pages (visitor chat, counsellor side) — not deployed, git-ignored
│   ├── data/courses/              courses.json (fees, syllabus) + brochures/*.pdf — the course catalogue
│   ├── sql/schema.sql             MySQL database, user and tables
│   ├── deploy/                    Caddyfile, systemd units (API, voice worker, portal), server guide
│   ├── docs/api-for-frontend-and-admin.md
│   ├── requirements.txt
│   ├── .env.example               every setting, with comments
│   └── README.md                  backend details
├── wordpress/                     PHP chat front end as a WordPress plugin (+ zip and README)
└── docs/                          LiveKit setup (voice); Plivo / Exotel phone-line setup
```

---

## Prerequisites

| Need | Version | Notes |
| --- | --- | --- |
| Python | 3.11 or newer | python.org (tick "Add to PATH" on Windows) |
| MySQL | 8.x | the company's MySQL server, or MySQL Community Server locally |
| Git | any | to clone the repository |
| A model key | one of | Groq (free tier at console.groq.com), OpenAI, Anthropic — or Ollama installed locally |
| Optional | | LiveKit Cloud account (calls, voice page; free Build plan), Meta WhatsApp Cloud API, Plivo/Exotel number, Node.js 22+ for the Admin Portal, ngrok for testing webhooks from a laptop |

---

## Installation

```bash
# 1. Clone
git clone https://github.com/<your-org>/<this-repo>.git
cd <this-repo>/disha-api

# 2. Virtual environment
python -m venv venv
venv\Scripts\activate            # Windows (if the venv is one level up, in aichatbot\: ..\venv\Scripts\activate)
# source venv/bin/activate       # Linux / macOS

# 3. Dependencies
pip install -r requirements.txt

# 4. Settings
copy .env.example .env           # Windows
# cp .env.example .env           # Linux / macOS
```

### Database

Open `sql/schema.sql`, replace `CHANGE-THIS-PASSWORD` with a password of your choice, then run it as the MySQL
root user:

```bash
mysql -u root -p < sql/schema.sql
# Windows, full path: "C:\Program Files\MySQL\MySQL Server 8.4\bin\mysql.exe" -u root -p < sql\schema.sql
```

This creates the `disha` database, the `disha` user and all tables. If you are using an existing MySQL server
instead, just create an empty database and a user with full rights on it: the API creates the tables itself on
first start.

---

## Configuration

Edit `disha-api/.env`. The minimum:

```ini
DATABASE_URL=mysql+pymysql://disha:YOUR-PASSWORD@localhost:3306/disha?charset=utf8mb4
LLM_PROVIDER=openai               # openai | groq | anthropic | ollama
OPENAI_API_KEY=sk-...             # and/or GROQ_API_KEY (Groq is used for phone calls: CALL_LLM_PROVIDER=groq)
CONSOLE_TOKEN=<long random secret>    # the admin side's token for /console/*, /phone/*, /admin/*
SITE_KEY=<long random secret>         # the website front end's key for /web/chat
PUBLIC_BASE_URL=https://disha.dhishaai.com   # public address of this API (brochure links for WhatsApp)
```

`.env.example` is organised in the order you need it (database, secrets, model, WhatsApp, voice, admin portal,
knowledge) with every key explained. The groups:

| Group | Keys | For |
| --- | --- | --- |
| Model | `LLM_PROVIDER`, `LLM_MODE`, `HYBRID_*`, `CALL_LLM_PROVIDER`, `ANSWER_CACHE` | who answers; fast provider on calls; fixed answers |
| WhatsApp | `WA_TOKEN` (permanent system-user token), `WA_PHONE_NUMBER_ID` (the ID, not the number), `WA_VERIFY_TOKEN` | WhatsApp channel |
| Voice / phone | `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LIVEKIT_SIP_TRUNK_ID`, `VOICE_STT_*`, `VOICE_TTS_*`, `CALL_CHECKING_*`, `VOICE_*_ENDPOINT_DELAY` | calls and the voice page |
| Phone line & callbacks | `PHONE_PROVIDER`, `PLIVO_NUMBER`, `EXOTEL_NUMBER`, `AUTO_CALLBACK_CALLS`, `CALLBACK_CALL_HOURS`, `CALLBACK_RETRY_MINUTES` | which number calls out; automatic callbacks |
| Admin Portal | `LMS_URL`, `LMS_EMAIL`, `LMS_PASSWORD` | enquiries pushed to the portal |
| Website knowledge | `WEBSITE_URL`, `WEBSITE_REFRESH_HOURS`, `WEBSITE_PAGES` | which site to read and how often |
| Office | `OFFICE_ADDRESS`, `OFFICE_HOURS`, `OFFICE_PHONE`, `OFFICE_EMAIL` | directions and contact answers |

Make secrets with `openssl rand -hex 24` (or any long random string).

---

## Running the project

```bash
cd disha-api
venv\Scripts\activate                       # or ..\venv\Scripts\activate if the venv is in the parent folder
uvicorn app.main:app --reload --port 8000
```

For voice (phone calls and the /disha/ page), a second terminal in the same folder:

```bash
venv\Scripts\activate                       # same venv as above
python -m app.voice_worker dev              # logs every call: "incoming call", "heard", "reply"
```

Wait for `Application startup complete`. On the first start the API creates any missing tables, seeds the starter
courses, counsellors and demo slots, and reads dhishaai.com in the background.

| Address | What |
| --- | --- |
| http://localhost:8000/docs | every endpoint, with "try it" buttons |
| http://localhost:8000/disha/ | the "Talk to Disha AI" voice page (needs `LIVEKIT_*` and `python -m app.voice_worker dev` running) |
| http://localhost:8000/test-chat/ | test chat (needs `SITE_KEY`) |
| http://localhost:8000/health | `{"ok": true}` |

For the WhatsApp webhook from a laptop, run ngrok in another terminal: `ngrok http 8000`. Voice needs no ngrok: the
worker connects out to LiveKit Cloud.

Optional, the Admin Portal (separate repository, Node.js 22+): `npm start` in its folder → http://localhost:4000.
Add a `counsellor` user for Disha there and put its login in `.env` (`LMS_*`).

---

## Checking it works

1. Open http://localhost:8000/test-chat/ and paste `SITE_KEY`. The bar at the top shows backend, model, website
   knowledge and voice status.
2. Ask: "What courses do you offer?", "Who are the founders?", "Any job openings?", "What is 2+2?" (refused).
3. "Book a free demo class" and follow Disha through to a booking. Then download the table:
   `GET /console/tables/appointments/csv` with header `Authorization: Bearer <CONSOLE_TOKEN>`.
4. "I want to talk to a counsellor", then open http://localhost:8000/test-chat/counsellor.html (paste
   `CONSOLE_TOKEN`), reply from there and press "Give back to Disha".

---

## Courses, fees, syllabus and brochures

The official course list lives in **`disha-api/data/courses/`**, not in code and not in the website copy:

```
data/courses/
├── courses.json          id, name, fee (before and after GST), duration, who it suits, summary, module list, brochure file
└── brochures/            one PDF per course, sent on WhatsApp by Disha and linked in the web chat
    ├── data-analytics.pdf
    ├── data-science.pdf
    ├── agentic-ai.pdf
    └── excel-pro.pdf
```

Disha quotes fees as "Rs 27,000 plus 18% GST, Rs 31,860 in total", answers "what does the course cover?" from the
module list, and sends the PDF when someone asks for a brochure (needs `PUBLIC_BASE_URL` in `.env`, because
WhatsApp downloads the file from `<PUBLIC_BASE_URL>/brochures/<file>.pdf`).

**To update a syllabus or a fee:** edit `courses.json` (any text editor; keep it valid JSON) and/or replace the PDF in
`brochures/` using the same file name. Disha picks the change up by itself within a minute; `POST /admin/refresh-courses`
(console token) applies it immediately, and `GET /admin/courses-status` shows what she currently holds.
**To add a course:** add a block to `courses` in `courses.json` and drop its PDF in `brochures/`.
`only_these: true` hides every other course row in the database, so the seeded sample courses are no longer quoted.

---

## Connecting the channels

| Channel | Where to set it up | Guide |
| --- | --- | --- |
| Website chat | install `wordpress/disha-receptionist.zip` on the WordPress site and point it at the API, or build the PHP front end against `POST /web/chat` | `wordpress/README-wordpress.md` |
| WhatsApp | Meta app → WhatsApp → Configuration → Webhook: `https://<host>/webhooks/whatsapp`, verify token = `WA_VERIFY_TOKEN`, subscribe to **messages**; link the app to the WhatsApp account once (`POST /<WABA_ID>/subscribed_apps`); `.env`: permanent token + Phone number ID | `disha-api/README.md` |
| Phone / voice | LiveKit Cloud project + `python -m app.voice_worker`; Plivo or Exotel SIP trunk → LiveKit India endpoint, dispatch rule for agent `disha` | `docs/livekit-setup.md`, `docs/phone-lines-plivo-exotel.md` |
| Counsellors | rows in the `staff` table (name, role, phone, status online/busy/out): `INSERT`/`UPDATE` in MySQL or the admin side; calls are transferred to `phone`; on chat the number and live status are given out | `disha-api/README.md` |
| Admin Portal | `LMS_URL`, `LMS_EMAIL`, `LMS_PASSWORD` | `disha-api/README.md` |

---

## API for the front end and the admin side

`disha-api/docs/api-for-frontend-and-admin.md` is the contract. In short:

| Call | Auth | Purpose |
| --- | --- | --- |
| `POST /web/chat` | `X-Site-Key` | visitor message in, Disha's reply out |
| `GET /web/greeting` | `X-Site-Key` | Disha's opening line + starter suggestions for the widget |
| `GET /web/messages?visitor_id=&after=` | `X-Site-Key` | replies typed by the team from the console |
| `GET /console/tables` · `/console/tables/{t}` · `/console/tables/{t}/csv` | Bearer `CONSOLE_TOKEN` | every table as JSON pages or a CSV download |
| `GET /console/appointments` · `/leads` · `/handoffs` · `/conversations` | Bearer | ready-made views |
| `GET /voice/config` · `POST /voice/token` | none / rate-limited | browser voice call (LiveKit room token) |
| `POST /phone/call` · `PUT /phone/line` | Bearer | outgoing calls, Plivo/Exotel switch |
| `GET /admin/courses-status` · `POST /admin/refresh-courses` | none / Bearer | course catalogue (fees, brochures) |
| `GET /admin/answers` · `POST /admin/clear-answers` | Bearer | the fixed answers Disha replays |
| `GET /brochures/<file>.pdf` | none | brochure PDFs (data/courses/brochures) |

---

## Deployment

Target layout: the Python service runs on the **LMS server** (in India), shares its MySQL, and is exposed as
`https://disha.dhishaai.com`; the website keeps only the two HTTP calls. `disha-api/deploy/README.md` has the steps:
MySQL (`sql/schema.sql` creates the `disha` database next to the LMS one), the API (`disha-api.service`) and the voice
worker (`disha-voice.service`) as systemd services, Caddy (or nginx) for HTTPS, counsellors in `staff`.
Then replace ngrok everywhere: Meta webhook → `https://disha.dhishaai.com/webhooks/whatsapp`, WordPress/PHP → the same
host and the new `SITE_KEY`, admin side → the new `CONSOLE_TOKEN`. LiveKit and Plivo need no change (the worker
connects out to LiveKit; the Plivo trunk points at LiveKit, not at the server).

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `DATABASE_URL must be a MySQL address` | `.env` still has a non-MySQL address |
| `Can't connect to MySQL server` | MySQL not running, or host/port wrong; remote server must allow your IP |
| `Access denied for user 'disha'` | password in `.env` differs from the one in `schema.sql` |
| Test chat says `HTTP 401: bad site key` | `SITE_KEY` in `.env` and the key you pasted differ; restart uvicorn after editing `.env` |
| Counsellor page says token rejected | same, for `CONSOLE_TOKEN` |
| `Agent failed (AuthenticationError)` | the model key is wrong or for the wrong provider |
| Company answers say "not on our website" | the website has not been read yet: `POST /admin/refresh-website` (Bearer) and check `GET /admin/website-status` |
| Calls ring but nobody answers / silence | the voice worker is not running, or the LiveKit dispatch rule has no agent `disha` |
| Plivo log: hangup code 4590 | trunk URI must be the LiveKit **India** endpoint and the Plivo account in the India region |
| Worker log: `failed to connect to livekit ... 401` / page: "invalid token" | `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET` don't match: create a new key in LiveKit → Settings → Keys, paste both from that dialog, restart uvicorn **and** the worker |
| Booking fails with "system issue" on a laptop | old `local-test.db` from before a schema change; the app now drops stale columns on start, otherwise delete the file and restart |
| Brochure not sent | WhatsApp: `PUBLIC_BASE_URL` missing (or the API has not yet seen a request through its public address); web chat gets a link, WhatsApp a PDF |
| WhatsApp: `Object with ID '+91 ...' does not exist` | `WA_PHONE_NUMBER_ID` holds the phone number; it must be the Phone number **ID** from API Setup |
| WhatsApp webhook verified but no messages arrive | subscribe to `messages` under Webhook fields, and link the app: `POST /<WABA_ID>/subscribed_apps` |
| Outbound call: `407 Proxy Authentication Required` | the LiveKit outbound trunk has no username/password: add the Plivo SIP credential; `LIVEKIT_SIP_TRUNK_ID` must be the `ST_...` id of that trunk |
| Phone: TTS error "No such model/version combination" | invalid `VOICE_TTS_*` combination, e.g. `VOICE_TTS_LANGUAGE=multi` with aura-2 |
| Disha says "I'm having a little trouble on my side" on every call | the model key is rejected (worker log shows e.g. `openai 401`); `curl.exe http://localhost:8000/agent/check` must return `"ok": true`; fix the key or set `LLM_PROVIDER=groq`, then restart both processes |

---

Built for DhishaAI Complete Analytics · dhishaai.com
