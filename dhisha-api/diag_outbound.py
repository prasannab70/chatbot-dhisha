import asyncio, sys
from livekit import api
from app.config import settings as s
from app.phone_line import e164

async def main(to):
    lk = api.LiveKitAPI(s.livekit_url, s.livekit_api_key, s.livekit_api_secret)
    try:
        trunks = await lk.sip.list_sip_outbound_trunk(api.ListSIPOutboundTrunkRequest())
        if not trunks.items:
            print("NO OUTBOUND TRUNK in LiveKit")
        for t in trunks.items:
            print(f"OUTBOUND TRUNK {t.sip_trunk_id} address={t.address} transport={t.transport} "
                  f"numbers={list(t.numbers)} user={t.auth_username!r} country={t.destination_country!r}")
        print(".env LIVEKIT_SIP_TRUNK_ID =", repr(s.livekit_sip_trunk_id))
        print(".env PLIVO_NUMBER =", repr(s.plivo_number))
        print("Dialling", e164(to), "... answer the phone")
        p = await lk.sip.create_sip_participant(api.CreateSIPParticipantRequest(
            sip_trunk_id=s.livekit_sip_trunk_id, sip_call_to=e164(to), sip_number=e164(s.plivo_number),
            room_name="diag-outbound", participant_identity="diag", wait_until_answered=True))
        print("ANSWERED - outbound works:", p.sip_call_id)
        await lk.room.delete_room(api.DeleteRoomRequest(room="diag-outbound"))
    except Exception as e:
        print("CALL FAILED:", e)
    finally:
        await lk.aclose()

asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "8618356215"))