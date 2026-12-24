"""Talk-to-Disha web page: lets the browser join a LiveKit room where the "disha" worker answers.

The page (static/disha-voice/, served at /disha/) asks POST /voice/token. This backend signs a short-lived
LiveKit token for a fresh room (web-...) whose room configuration dispatches the Disha worker, and returns the
token with the LiveKit URL. LIVEKIT_API_SECRET never reaches the browser.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import time
import uuid
from collections import defaultdict, deque

from fastapi import APIRouter, HTTPException, Request

from ..config import settings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/voice", tags=["voice"])
_hits: dict[str, deque] = defaultdict(deque)


def ready() -> bool:
    return bool(settings.livekit_url and settings.livekit_api_key and settings.livekit_api_secret)


def _limited(ip: str) -> bool:
    now, q = time.time(), _hits[ip]
    while q and q[0] < now - 60:
        q.popleft()
    if len(q) >= settings.voice_calls_per_minute:
        return True
    q.append(now)
    return False


@router.get("/config")
def voice_config():
    """What the page needs to know before starting (no secrets)."""
    return {"ready": ready(), "agent": settings.voice_agent_name, "provider": "livekit"}


@router.post("/token")
def create_token(request: Request):
    if not ready():
        raise HTTPException(503, "Voice is not set up yet: put LIVEKIT_URL, LIVEKIT_API_KEY and LIVEKIT_API_SECRET in .env and restart.")
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0].strip()
    if _limited(ip):
        raise HTTPException(429, "Too many calls started from this device; please wait a minute.")
    from livekit import api
    room = f"web-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    identity = f"visitor-{uuid.uuid4().hex[:8]}"
    token = (api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
             .with_identity(identity).with_name("Website visitor")
             .with_ttl(dt.timedelta(minutes=20))
             .with_grants(api.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True,
                                          can_publish_data=True))
             .with_room_config(api.RoomConfiguration(
                 name=room, empty_timeout=60, max_participants=3,
                 agents=[api.RoomAgentDispatch(agent_name=settings.voice_agent_name,
                                               metadata=json.dumps({"direction": "web"}))])))
    log.info("web call %s for %s", room, identity)
    return {"url": settings.livekit_url, "token": token.to_jwt(), "room": room, "identity": identity}
