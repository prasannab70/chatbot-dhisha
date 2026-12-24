# Phone calls and the voice page through LiveKit

```
Caller ──> Plivo / Exotel number ──(SIP trunk, India)──> LiveKit Cloud ──> Disha voice worker ──> Disha API (agent, tools, MySQL)
Browser ──> /disha/ page ──(WebRTC)──────────────────────> LiveKit Cloud ──┘    (python -m app.voice_worker)
```

LiveKit carries the call and does speech-to-text / text-to-speech (LiveKit Inference). The **voice worker** is a second
process from `disha-api/`; every sentence the caller says goes through the same agent, prompt, tools and model as the
website chat and WhatsApp (`app/voice_turn.py` → `app/agent.py`). Bookings, callbacks, counsellor transfer and the
"one moment, let me check" fillers all live in the worker, not in LiveKit.

Why LiveKit: it is one of the two platforms Plivo accepts for Indian numbers over SIP trunking, because its India
region keeps the call's signalling and media inside India (TRAI rule; other platforms fail with hangup code 4590).

## 0. Before anything: the Plivo account region

Plivo console → account settings: the **data region must be India**. It is chosen when the account is created and
cannot be changed. If yours says US or EU, create a new organisation under the same login with region India and move
(or re-buy) the number there; otherwise every route fails with 4590. The number must be KYC-approved.

## 1. LiveKit Cloud project (free Build plan, no card)

1. Sign up at https://cloud.livekit.io and create a project, e.g. `disha`.
2. **Settings → Keys → Create key**. Copy the **URL** (`wss://disha-xxxx.livekit.cloud`), **API key** and **secret**.
3. **Settings → Project → SIP URI**: note it, e.g. `sip:abc123xyz.sip.livekit.cloud`. The part before `.sip.livekit.cloud`
   (`abc123xyz`) is your SIP subdomain. Your **India endpoint** is therefore

   `abc123xyz.india.sip.livekit.cloud`

   (region pinning: `<subdomain>.<region>.sip.livekit.cloud`, region `india`).

## 2. Tell the backend

In `disha-api/.env`:

```
LIVEKIT_URL=wss://disha-xxxx.livekit.cloud
LIVEKIT_API_KEY=APIxxxxxxxx
LIVEKIT_API_SECRET=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
VOICE_AGENT_NAME=disha
LIVEKIT_SIP_TRUNK_ID=                 # step 4, only for outgoing calls
VOICE_STT_MODEL=deepgram/nova-3
VOICE_STT_LANGUAGE=en                 # "multi" if callers mix Hindi/Kannada and English
VOICE_TTS_MODEL=deepgram/aura-2
VOICE_TTS_VOICE=athena                # try apollo (male), odysseus; or cartesia/sonic-3 + a voice id
PHONE_PROVIDER=plivo
PLIVO_NUMBER=+918065539797
```

Remove the old `RETELL_*` lines. Then:

```
cd disha-api
venv\Scripts\activate                    # or ..\venv\Scripts\activate when the venv is in aichatbot\
pip install -r requirements.txt          # adds livekit-agents
uvicorn app.main:app --reload            # terminal 1: the API
python -m app.voice_worker dev           # terminal 2: the voice worker (logs every call)
```

The worker prints `registered worker ... agent_name: disha`. Open http://localhost:8000/disha/ , allow the
microphone and talk to her: that already works, no phone number needed. (On a server: `deploy/disha-voice.service`.)

## 3. Incoming calls: Plivo trunk → LiveKit

**LiveKit side** (LiveKit Cloud → **Telephony**):

1. **Trunks → Create → Inbound trunk**: name `plivo-in`, numbers `+918065539797`. Leave auth empty (Plivo does not send
   credentials on inbound). Optionally restrict **Allowed addresses** to Plivo's SIP IP ranges from Plivo's docs.
2. **Dispatch rules → Create**: rule type **Individual** (one room per call), room prefix `call-`, trunk `plivo-in`,
   and under *Agents* add agent name **`disha`**. Without the agent name the room opens and nobody answers.

**Plivo side** (Plivo console → **SIP Trunking**):

3. **Origination URI → Add**: `abc123xyz.india.sip.livekit.cloud;transport=tcp`
   (your own subdomain; `india` is what makes Plivo accept it). Save.
4. **Inbound trunk**: use the trunk you already have for the number and change its URI from `sip.retellai.com` to the
   new origination URI, or create a new inbound trunk with it and assign the number. Make sure the number is attached to
   exactly one inbound trunk.
5. Call the number from a mobile. Plivo → SIP Trunking → Logs: the call must show *answered*, not `4590`. Terminal 2
   shows `incoming call call-... from +91 ...` and every `heard` / `reply` line.

Exotel instead of Plivo: ask Exotel to point the SIP trunk destination at the same India URI; the LiveKit side is
identical (second inbound trunk `exotel-in`, same dispatch rule or a second one with agent `disha`).

## 4. Outgoing calls (callbacks, demo reminders)

LiveKit → Telephony → **Trunks → Create → Outbound trunk**: name `plivo-out`, address `<trunk_id>.zt.plivo.com`
(Plivo → SIP Trunking → Outbound trunk → *Termination SIP Domain*), transport TCP, numbers `+918065539797`,
username/password = the Plivo SIP credential you created earlier, and **destination country `in`** (keeps the call on
LiveKit's India servers). Copy the trunk id (`ST_...`) into `LIVEKIT_SIP_TRUNK_ID`. Restart uvicorn. Then:

```
curl.exe -X POST -H "Authorization: Bearer <CONSOLE_TOKEN>" -H "Content-Type: application/json" ^
  -d "{\"to\":\"98765 43210\",\"name\":\"Kumar\",\"reason\":\"the callback you asked for\"}" http://localhost:8000/phone/call
```

Disha opens with: "Hello Kumar, this is Disha from DhishaAI Complete Analytics. I'm calling about the callback you
asked for. Is this a good time to talk?"

## 5. Counsellor transfer

When a caller asks for a counsellor, the agent's `handoff` tool picks an available counsellor and the worker transfers
the call to `staff.phone` (SIP REFER through the trunk; Plivo supports it). Edit the numbers in the `staff` table
(or the admin portal). If the transfer is refused, Disha says the counsellor will call back; the handoff is already
recorded.

Browser calls cannot be transferred to a phone; Disha says the counsellor will get in touch.

## 6. Cost (approximate, ex-GST)

| Item | Amount |
| --- | --- |
| LiveKit Build plan | ₹0: 1,000 agent minutes + 1,000 SIP minutes a month; Ship $50/month for 5,000, then $0.01/min |
| Speech (Inference): Deepgram nova-3 + aura-2 | about ₹1.5–2.5 per minute (Cartesia similar; avoid ElevenLabs voices, ~₹4+) |
| Plivo | number rent + about ₹0.38 per minute |
| Your model (Groq / OpenAI) | ₹0.1–0.3 per minute |

So roughly ₹2–3 per minute all-in, against ₹6.5+ with a bundled platform.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Plivo log: `domestic_anchored_terms_not_met` / 4590 | URI does not contain `.india.`; Plivo account region is not India |
| Call connects, silence, then hangs up | worker not running, or the dispatch rule has no agent `disha`; `python -m app.voice_worker dev` must show the call |
| "trying to generate reply without an LLM" | you are on an old `app/voice_worker.py`; pull again |
| Replies feel slow / "one moment" every time | set `CALL_LLM_PROVIDER=groq` (sub-second answers on calls), keep `CALL_CHECKING_SECONDS=2.5` and `CALL_CHECKING_EVERY_TURNS=3`; lower `VOICE_MAX_ENDPOINT_DELAY` (default 1.2 s) if she waits too long after you stop talking, raise it if she cuts you off |
| Disha hears digits wrongly | `VOICE_STT_LANGUAGE=en` for English-only callers; `multi` only if people switch languages |
| Voice page: "Voice is not set up yet" | `LIVEKIT_*` missing in `.env`; restart uvicorn |
| Worker: `failed to connect to livekit ... 401`; page: "could not establish signal connection: invalid token" | key/secret pair wrong or from another project: create a new key, copy both values from the same dialog, restart uvicorn and the worker |
| Disha answers "I'm having a little trouble on my side" | the model, not LiveKit: worker log shows the cause (e.g. `openai 401` = bad `OPENAI_API_KEY`); check with `curl.exe http://localhost:8000/agent/check` |
| Voice page connects but no reply | worker not running; browser console shows the room name, worker log should show `web call web-...` |
| `/phone/call` → 502 trunk error | `LIVEKIT_SIP_TRUNK_ID` wrong, or the outbound trunk lacks the number / credentials |
