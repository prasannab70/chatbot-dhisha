# Disha API: what the PHP front end and the admin side call

Base address: `http://localhost:8000` on a laptop, `https://disha.dhishaai.com` on the server.
Every request and reply is JSON unless noted. Interactive reference with "try it" buttons: `/docs`.

## 1. Website chat (the PHP chat widget)

Header on every call: `X-Site-Key: <SITE_KEY from .env>`. Keep the key on the server side (PHP), never in the
browser; the browser talks to your PHP page, and PHP calls Disha.

| Call | Body / query | Reply |
| --- | --- | --- |
| `GET /web/greeting` | none | `{"text": "Hi, I'm Disha from DhishaAI. ...", "suggestions": ["What courses do you offer?", "Which course suits me?", "Book a free demo class", "Talk to a counsellor", "Where is your office?", "About DhishaAI"]}` |
| `POST /web/chat` | `{"visitor_id": "<random id you keep per visitor>", "text": "What courses do you offer?"}` optional `"name"`, `"phone"` | `{"reply": "...", "suggestions": ["Tell me about Data Analytics", ...], "muted": false, "conversation_id": "web:<visitor_id>", "last_id": 12}` |
| `GET /web/messages?visitor_id=<id>&after=<last_id>` | poll every few seconds while `muted` is true | `{"messages": [{"id": 13, "from": "counsellor", "text": "..."}], "muted": true, "last_id": 13}` |

Rendering a reply: Disha writes a tiny markdown - `**bold**`, lines starting with `- ` are bullet points, a blank line
separates blocks, and plain URLs. Render exactly that (bold, `<ul><li>`, `<p>` per line, links) and keep the line
breaks; do not strip newlines or the replies turn into one paragraph. `static/test-chat/index.html` has a 10-line
`md()` function you can copy.

How the widget should behave:

1. When the chat panel opens, call `GET /web/greeting` and show `text` as Disha's first bubble, before the visitor
   types anything, with `suggestions` as tappable buttons under it.
2. Send what the visitor types (or the button they tapped) with `POST /web/chat`. Show `reply`, then render the
   reply's `suggestions` as buttons (it is an empty list when Disha has asked for a name, number, date or time:
   then just show the text box). Tapping a button sends its text as the next message. Remove the old buttons
   when a new message is sent.
   (On WhatsApp the same suggestions are sent as native tappable buttons (up to 3) or a "Choose" list (4-10 rows);
   tapping one sends the question behind the label back to Disha.)
3. Chats are never transferred to a counsellor: when a visitor asks to talk to one, Disha gives that counsellor's
   number and whether they are free right now, and offers to schedule a call back. Nobody replies inside the chat,
   so `/web/messages` polling is optional (it only re-reads the thread, e.g. after a page reload).

- `visitor_id`: letters, digits, `-`, `_`; up to 40 characters. Use the same id across pages so the conversation
  continues (a cookie or localStorage value).
- `muted: true` means a counsellor has taken over that chat; Disha stops answering and the counsellor's replies
  arrive through `/web/messages`.
- `reply` may contain simple Markdown (`**bold**`, bullet lines, links).
- Errors: `401` wrong site key, `422` empty text, `429` too many messages (20 per minute per visitor and per IP),
  `502` the model failed.

PHP example:

```php
$r = curl_init('https://disha.dhishaai.com/web/chat');
curl_setopt_array($r, [
  CURLOPT_POST => true, CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 90,
  CURLOPT_HTTPHEADER => ['Content-Type: application/json', 'X-Site-Key: ' . SITE_KEY],
  CURLOPT_POSTFIELDS => json_encode(['visitor_id' => $visitorId, 'text' => $text]),
]);
$reply = json_decode(curl_exec($r), true);   // $reply['reply']
```

A complete working PHP front end is in `wordpress/disha-receptionist/` (a WordPress plugin: bubble, chat panel,
polling for counsellor replies). Copy from it or install it as it is.

## 2. Voice ("Talk to Disha AI")

The page `/disha/` is ready to use or to embed in an iframe. If you build your own page:

| Call | Reply |
| --- | --- |
| `GET /voice/config` | `{"ready": true, "agent": "disha", "provider": "livekit"}` |
| `POST /voice/token` | `{"url": "wss://….livekit.cloud", "token": "<jwt, 20 min>", "room": "web-…", "identity": "visitor-…"}` → with `livekit-client` (bundled at `/disha/livekit-client.js`): `room = new LivekitClient.Room(); await room.connect(url, token); await room.localParticipant.setMicrophoneEnabled(true)`; attach the agent's audio track on `TrackSubscribed`. The token already asks LiveKit to dispatch the Disha worker into the room. |

Phone calls need no front end: the number (Plivo/Exotel) rings LiveKit over SIP, and the Disha voice worker
(`python -m app.voice_worker`) answers from this backend's agent.

## 3. Data for the admin side

Header on every call: `Authorization: Bearer <CONSOLE_TOKEN from .env>`.

### Every table, as JSON or CSV

| Call | Reply |
| --- | --- |
| `GET /console/tables` | `[{"table": "appointments", "rows": 42, "columns": [...]}, ...]` |
| `GET /console/tables/{table}?limit=200&offset=0` | `{"columns": [...], "rows": [[...], ...]}` newest first |
| `GET /console/tables/{table}/csv` | the whole table as a CSV file (`Content-Disposition: attachment`), opens in Excel |

Tables and what the user gave:

| Table | Holds |
| --- | --- |
| `appointments` | every booking: type (demo / counselling), date, time, student name, phone, course, who it is for, counsellor, source (bot_chat / bot_call), status |
| `leads` | every person who gave a number: name, phone, course of interest, source, note (enquiry / booked / brochure / callback: reason) |
| `handoffs` | callbacks requested and counsellor handoffs: conversation, channel, summary, preferred time, done |
| `conversations` | one per visitor / WhatsApp number / call: phone, name, channel, whether a counsellor owns it |
| `messages` | every message of every conversation (user, Disha, counsellor, tool calls) |
| `message_log` | WhatsApp sends (confirmations, reminders) and their status |
| `courses`, `staff`, `working_hours`, `demo_slots` | the catalogue, counsellors and timings Disha books against |
| `lms_sync` | what was sent to the admin portal (status, error, portal enquiry id) |

### Ready-made views

| Call | Reply |
| --- | --- |
| `GET /console/summary` | bookings today, bookings made by Disha, handoffs waiting, leads |
| `GET /console/appointments?from_date=YYYY-MM-DD` | upcoming bookings with counsellor and course names |
| `GET /console/leads` | latest 100 leads |
| `GET /console/callbacks?status=` | everyone who asked for a call back: name, phone, asked_at, call_at, counsellor, status, attempts, last_error |
| `GET /console/handoffs` | callbacks and handoffs, newest first |
| `GET /console/conversations?limit=100` | latest conversations |
| `GET /console/conversations/{id}/messages?tools=false` | one conversation's transcript |
| `GET /console/staff` · `PUT /console/staff/{id}/status {"status": "online|busy|out"}` | counsellor presence (Disha only connects callers to online counsellors) |

### Admin portal (the Node app)

With `LMS_URL`, `LMS_EMAIL`, `LMS_PASSWORD` set, every lead, booking, brochure request and callback is also created
as an **Enquiry** in the portal (or a follow-up on the open enquiry for that number), so the admin sees them there
without calling this API. `GET /admin/lms-status`, `POST /admin/lms-check`, `POST /admin/lms-retry`.

### Website knowledge

`GET /admin/website-status` (what was read from dhishaai.com and when); `POST /admin/refresh-website` (re-read now).
Bearer token on both.

## 4. Webhooks (set once, no front end)

| System | Address |
| --- | --- |
| Meta WhatsApp | `https://<host>/webhooks/whatsapp` (verify token = `WA_VERIFY_TOKEN`) |
| Plivo / Exotel SIP trunk | LiveKit India SIP endpoint (`docs/livekit-setup.md`), not this host |
