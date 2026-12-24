# Indian phone number for Disha: Plivo or Exotel

```
Caller ──> Plivo or Exotel number ──(SIP trunk, India endpoint)──> LiveKit Cloud ──> Disha voice worker ──> Disha API
```

LiveKit and the backend stay the same. Only the phone company in front of LiveKit changes. The full setup (LiveKit
project, trunks, dispatch rule, worker) is in **livekit-setup.md**; this page is only about the two phone companies.

- **Incoming calls:** each number's SIP trunk points at your LiveKit **India** endpoint
  (`<subdomain>.india.sip.livekit.cloud;transport=tcp`); add the number to a LiveKit inbound trunk with a dispatch
  rule for agent `disha`. Calls to either number work.
- **Outgoing calls:** Disha calls from the number of the active line, set by `PHONE_PROVIDER` (`plivo` or `exotel`),
  through the LiveKit outbound trunk for that company.

## 1. Plivo (about ₹200 a month for the number, ₹0.38 a minute, pay as you go)

1. Plivo account **in the India data region** (chosen at sign-up, cannot be changed), KYC, rent an Indian number.
2. SIP Trunking → Credentials: a username and password (used by LiveKit's outbound trunk).
3. SIP Trunking → Outbound trunk → copy the **Termination SIP Domain** (`<trunk_id>.zt.plivo.com`) → LiveKit outbound trunk address.
4. SIP Trunking → Origination URI → `<subdomain>.india.sip.livekit.cloud;transport=tcp` → Inbound trunk with this URI → assign the number.
5. Plivo requires the India anchoring; a trunk pointing anywhere outside India ends every call with hangup code 4590.

## 2. Exotel (plan from ₹9,999 for 5 months, includes 1 number)

1. Complete KYC and ask Exotel (hello@exotel.com) to enable SIP trunking.
2. Trunk destination URI: `sip:<subdomain>.india.sip.livekit.cloud:5060;transport=tcp`; map your number; add credentials.
3. App Bazaar: a flow with a **Connect** applet, *Dial whom* = `sip:<trunk_sid>`, attached to the number.
4. In LiveKit: a second inbound trunk `exotel-in` with the number (and an outbound trunk if Disha should call out from it).

## 3. Tell the backend (disha-api/.env)

```
PHONE_PROVIDER=plivo          # line Disha calls OUT from: plivo | exotel
PLIVO_NUMBER=+918065539797
EXOTEL_NUMBER=+918047112233
LIVEKIT_SIP_TRUNK_ID=ST_...   # the LiveKit outbound trunk of the active line
OUTBOUND_CALLS_PER_HOUR=30
```

Restart uvicorn and the voice worker. The worker's `incoming call` lines show which line a call came in on.

## 4. Switch lines and make Disha call someone

These requests use your `CONSOLE_TOKEN` (Windows `curl.exe`):

```
REM which line is active
curl.exe -H "Authorization: Bearer change-me-too" http://localhost:8000/phone/line

REM switch outgoing calls to Exotel (until restart; change PHONE_PROVIDER in .env to make it permanent)
curl.exe -X PUT -H "Authorization: Bearer change-me-too" -H "Content-Type: application/json" -d "{\"provider\":\"exotel\"}" http://localhost:8000/phone/line

REM Disha calls Kumar from the active line
curl.exe -X POST -H "Authorization: Bearer change-me-too" -H "Content-Type: application/json" -d "{\"to\":\"98765 43210\",\"name\":\"Kumar\",\"reason\":\"the callback you asked for\"}" http://localhost:8000/phone/call
```

## Notes

- Caller numbers from either company (`09876543210`, `919876543210`, `+919876543210`) are cleaned to `+91 98765 43210`.
- Outgoing calls: only to people who asked (callbacks, demo reminders), 9:00–20:00, respect DND for promotional calls.
- Cost per minute ≈ phone company (₹0.38) + LiveKit speech (₹1.5–2.5) + your model; the LiveKit platform minutes are
  free up to 1,000 a month on the Build plan.
