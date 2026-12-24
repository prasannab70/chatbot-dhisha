"""Phone line switch (Plivo or Exotel) and outgoing calls through LiveKit.

GET  /phone/line            which line is active and which numbers are set
PUT  /phone/line            {"provider": "plivo" | "exotel"}  - switch the outgoing line (until restart)
POST /phone/call            {"to": "98765 43210", "name": "Kumar", "reason": "your demo class booking"}
                            Disha calls the person from the active line's number.
All need the console token (Authorization: Bearer <CONSOLE_TOKEN>).

An outgoing call = a LiveKit room: the "disha" worker is dispatched into it with the call details, then the
person is dialled through the LiveKit outbound SIP trunk (LIVEKIT_SIP_TRUNK_ID), which hands the call to Plivo/Exotel.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import phone_line, tools
from .tools import require_token
from ..config import settings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/phone", tags=["phone"], dependencies=[Depends(require_token)])
_recent: deque = deque()


@router.get("/line")
def get_line():
    return {"active": phone_line.active(),
            "numbers": {line: phone_line.number_of(line) or None for line in phone_line.LINES},
            "note": "Incoming calls work on every number whose trunk points at LiveKit; "
                    "the active line is the one Disha calls out from."}


class LineIn(BaseModel):
    provider: str


@router.put("/line")
def set_line(inp: LineIn):
    p = inp.provider.lower().strip()
    if p not in phone_line.LINES:
        raise HTTPException(422, "provider must be plivo or exotel")
    if not phone_line.number_of(p):
        raise HTTPException(422, f"{p.upper()}_NUMBER is not set in .env")
    settings.phone_provider = p
    log.info("outgoing phone line switched to %s", p)
    return get_line()


class CallIn(BaseModel):
    to: str
    name: str | None = None
    reason: str | None = None     # e.g. "the callback you asked for", "your demo class tomorrow"


async def _place_call(room: str, to_e164: str, from_e164: str, meta: dict) -> str:
    from livekit import api
    lk = api.LiveKitAPI(settings.livekit_url, settings.livekit_api_key, settings.livekit_api_secret)
    try:
        await lk.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(
            agent_name=settings.voice_agent_name, room=room, metadata=json.dumps(meta)))
        p = await lk.sip.create_sip_participant(api.CreateSIPParticipantRequest(
            sip_trunk_id=settings.livekit_sip_trunk_id, sip_call_to=to_e164, sip_number=from_e164,
            room_name=room, participant_identity=f"caller-{to_e164}", participant_name=meta.get("name") or to_e164,
            wait_until_answered=False, krisp_enabled=True))
        return p.sip_call_id
    finally:
        await lk.aclose()


@router.post("/call")
async def call(inp: CallIn):
    if not (settings.livekit_url and settings.livekit_api_key and settings.livekit_api_secret):
        raise HTTPException(503, "LIVEKIT_URL / LIVEKIT_API_KEY / LIVEKIT_API_SECRET are not set in .env")
    if not settings.livekit_sip_trunk_id:
        raise HTTPException(503, "LIVEKIT_SIP_TRUNK_ID is not set in .env (LiveKit -> Telephony -> outbound trunk, st_...)")
    line = phone_line.active()
    if not line["number"]:
        raise HTTPException(503, f"No number for the active line ({line['provider']}): set "
                                 f"{line['provider'].upper()}_NUMBER in .env, or switch with PUT /phone/line")
    try:
        to = tools._norm_phone(inp.to)
    except tools.ToolError as e:
        raise HTTPException(422, str(e))
    now = time.time()
    while _recent and _recent[0] < now - 3600:
        _recent.popleft()
    if len(_recent) >= settings.outbound_calls_per_hour:
        raise HTTPException(429, "Outgoing call limit for this hour reached (OUTBOUND_CALLS_PER_HOUR)")
    room = f"call-out-{int(now)}-{phone_line.e164(to)[1:]}"
    meta = {"direction": "outbound", "name": inp.name or "", "reason": inp.reason or "", "phone": to, "line": line["provider"]}
    try:
        sip_call_id = await asyncio.wait_for(_place_call(room, phone_line.e164(to), line["number"], meta), timeout=20)
    except asyncio.TimeoutError:
        raise HTTPException(502, "LiveKit did not answer in time")
    except Exception as e:
        detail = str(e)[:300]
        if "trunk" in detail.lower():
            detail = f"LiveKit could not use the outbound trunk {settings.livekit_sip_trunk_id}: {detail}"
        raise HTTPException(502, f"Could not place the call: {detail}")
    _recent.append(now)
    log.info("outgoing call %s to %s via %s (%s)", room, to, line["provider"], line["number"])
    return {"call_id": room, "sip_call_id": sip_call_id, "from": line["number"], "line": line["provider"], "to": to}
