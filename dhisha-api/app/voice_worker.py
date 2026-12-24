"""Disha on the phone and in the browser, through LiveKit.

LiveKit Cloud carries the call (SIP from the Plivo/Exotel number, or WebRTC from the /disha/ page) and runs
speech-to-text and text-to-speech. This worker is the "brain": every caller sentence goes through
app/voice_turn.py -> app/agent.py, the same code that answers the website chat and WhatsApp.

Run it next to the API (it is a second process):
    python -m app.voice_worker dev        # laptop: verbose logs, reloads on change
    python -m app.voice_worker start      # server (deploy/disha-voice.service)

It registers with LiveKit as agent "disha" (VOICE_AGENT_NAME). Rooms reach it in three ways:
  - incoming phone calls: the LiveKit dispatch rule for the SIP trunk names agent "disha"
  - outgoing phone calls: POST /phone/call creates the room, dispatches "disha" and dials the number
  - the web page: POST /voice/token hands the browser a token whose room config dispatches "disha"
Settings come from disha-api/.env (LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET, VOICE_*).
"""
from __future__ import annotations

import asyncio
import json
import re
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")   # the LiveKit SDK reads LIVEKIT_* from the environment

from livekit import api, rtc  # noqa: E402
from livekit.agents import Agent, AgentSession, JobContext, JobProcess, WorkerOptions, cli, inference, llm  # noqa: E402
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions  # noqa: E402

from . import agent, phone_line  # noqa: E402
from . import voice_turn as vt  # noqa: E402
from .config import settings  # noqa: E402

log = logging.getLogger("disha.voice")

# Speech plugins must be imported on the main thread when the worker starts (LiveKit registers them then);
# importing inside a call raises "Plugins must be registered on the main thread".
try:
    from livekit.plugins import deepgram as _deepgram
except ImportError:
    _deepgram = None
try:
    from livekit.plugins import cartesia as _cartesia
except ImportError:
    _cartesia = None
try:
    from livekit.plugins import silero as _silero
except ImportError:
    _silero = None


SIP = rtc.ParticipantKind.PARTICIPANT_KIND_SIP
ANSWER_TIMEOUT = 75          # seconds to wait for an outgoing call to be answered
# Disha said goodbye (from the model, not only the quick "bye" shortcut): hang up after she finishes speaking
_FAREWELL = re.compile(r"\b(good ?bye|bye( bye)?|have a (wonderful|great|nice|good|lovely|pleasant) (day|evening|weekend|time)|"
                       r"take care)\b", re.I)


@dataclass
class CallState:
    call_id: str
    phone: str | None
    direction: str                      # inbound | outbound | web
    caller_spoke: bool = False
    asked_else: bool = False
    asked_number: bool = False
    failures: int = 0
    checks: int = 0
    turns: int = 0
    last_check_turn: int = -99
    pending: tuple[str, str | None] | None = None    # ("transfer", number) | ("end", None), done after Disha finishes speaking
    extra: dict = field(default_factory=dict)
    session: object = None                           # the AgentSession, for speech outside the current turn


# ---------------------------------------------------------------------------------------------------------------
# Disha as a LiveKit "LLM": the pipeline hands us the caller's words, we answer from app/agent.py
# ---------------------------------------------------------------------------------------------------------------
class DishaLLM(llm.LLM):
    def __init__(self, state: CallState) -> None:
        super().__init__()
        self.state = state

    @property
    def model(self) -> str:
        return "disha-agent"

    @property
    def provider(self) -> str:
        return "disha"

    def chat(self, *, chat_ctx: llm.ChatContext, tools: list[llm.Tool] | None = None,
             conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS, **_: object) -> "DishaStream":
        return DishaStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class DishaStream(llm.LLMStream):
    _llm: DishaLLM

    def _emit(self, text: str) -> None:
        self._event_ch.send_nowait(llm.ChatChunk(id=str(uuid.uuid4()), delta=llm.ChoiceDelta(role="assistant", content=text)))

    def _heard(self) -> str:
        for item in reversed(self._chat_ctx.items):
            if getattr(item, "type", "") == "message" and item.role == "user":
                return (item.text_content or "").strip()
        return ""

    async def _run(self) -> None:
        st = self._llm.state
        raw = self._heard()
        number_mode = st.asked_number or vt.number_talk(raw)
        text = vt.clean_heard(raw, number_mode, first_question=not st.caller_spoke)
        if text.strip():
            st.caller_spoke = True
        log.info("heard [%s]: %s%s", st.call_id, raw[:120], f"   ->   {text[:120]}" if text != raw else "")
        if not text:
            return
        if vt.is_noise(text):
            self._emit(vt.RETRY)
            return
        transfer: str | None = None
        end = False
        try:
            if number_mode and vt.partial_number(text):   # caller paused inside the number: wait for the rest
                reply = vt.HOLD
            else:
                quick = await asyncio.to_thread(vt.small_talk, st.call_id, st.phone, text, st.asked_else)
                if quick:
                    reply, end = quick
                else:
                    st.turns += 1
                    job = asyncio.ensure_future(asyncio.to_thread(vt.turn, st.call_id, st.phone, text))
                    wait = settings.call_checking_seconds
                    may_fill = wait > 0 and st.turns - st.last_check_turn >= max(1, settings.call_checking_every_turns)
                    if may_fill:
                        done, _ = await asyncio.wait({job}, timeout=wait)
                        if not done and st.session is not None:
                            # Slow answer (a lookup). Finish THIS turn with the filler so it is spoken right now, and
                            # speak the answer as a separate utterance the moment it is ready (see _answer_later).
                            # (Streaming the filler inside this turn does not work: the speech pipeline holds back the
                            # last sentence of a stream until more text arrives, so it played together with the answer.)
                            filler = vt.CHECKING[st.checks % len(vt.CHECKING)]
                            st.checks += 1
                            st.last_check_turn = st.turns
                            asyncio.ensure_future(self._answer_later(job))
                            self._emit(filler)
                            return
                    reply, transfer, end = await job
            st.failures = 0
        except agent.RateLimited:
            log.warning("[%s] model rate limit", st.call_id)
            reply = vt.BUSY
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("[%s] turn failed", st.call_id)
            st.failures += 1
            reply = vt.RETRY if st.failures < 2 else vt.FALLBACK   # first failure is often a mishearing
        self._finish(reply, transfer, end)

    async def _answer_later(self, job: "asyncio.Future") -> None:
        """The answer to a slow turn: spoken as its own utterance once ready (queued after the filler)."""
        st = self._llm.state
        try:
            reply, transfer, end = await job
            st.failures = 0
        except agent.RateLimited:
            reply, transfer, end = vt.BUSY, None, False
        except Exception:
            log.exception("[%s] deferred turn failed", st.call_id)
            st.failures += 1
            reply, transfer, end = (vt.RETRY if st.failures < 2 else vt.FALLBACK), None, False
        text = self._finish(reply, transfer, end, emit=False, defer_pending=True)
        if text:
            try:
                await st.session.say(text)
            except RuntimeError:          # the call ended while we were looking it up
                return
        if st.extra.get("deferred_pending"):      # end / transfer only after the answer has been spoken
            st.pending, st.extra["pending_at"] = st.extra.pop("deferred_pending"), time.time()

    def _finish(self, reply: str | None, transfer: str | None, end: bool, emit: bool = True,
                defer_pending: bool = False) -> str | None:
        """Bookkeeping shared by the normal and the deferred path; emits (or returns) the reply text."""
        st = self._llm.state
        st.asked_else = vt.asked_else(reply)
        st.asked_number = reply == vt.HOLD or vt.number_talk(reply)
        if not end and not transfer and reply and _FAREWELL.search(reply) and not reply.rstrip().endswith("?"):
            end = True   # the model closed the conversation ("Have a great day!"): end the call too
        action = ("transfer", transfer) if transfer else (("end", None) if end else None)
        if action and defer_pending:
            st.extra["deferred_pending"] = action
        elif action:
            st.pending, st.extra["pending_at"] = action, time.time()
        log.info("reply [%s]: %s%s", st.call_id, (reply or "")[:100], f"  -> transfer {transfer}" if transfer else ("  -> end" if end else ""))
        if reply and emit:
            self._emit(reply)
        return reply


async def _callback_result(meta: dict, answered: bool) -> None:
    """A callback Disha placed (app/callbacks.py): record whether the person picked up (retries if not)."""
    if meta.get("callback_id"):
        from . import callbacks
        try:
            await asyncio.to_thread(callbacks.report, meta["callback_id"], answered)
        except Exception:
            log.exception("could not record the callback result")


async def _close_room(ctx: JobContext) -> None:
    try:
        await ctx.api.room.delete_room(api.DeleteRoomRequest(room=ctx.room.name))
    except Exception:
        pass
    ctx.shutdown(reason="call ended")


# ---------------------------------------------------------------------------------------------------------------
# One call = one LiveKit room = one job
# ---------------------------------------------------------------------------------------------------------------
def _make_vad():
    """Local Silero VAD when the plugin is installed (no network), else LiveKit Inference's."""
    if _silero is not None:
        try:
            return _silero.VAD.load()
        except Exception as e:
            log.warning("local Silero VAD failed (%s); using LiveKit Inference VAD", e)
    return inference.VAD(model="silero")


def _has_plugin(name: str) -> bool:
    mod = {"deepgram": _deepgram, "cartesia": _cartesia, "silero": _silero}.get(name)
    if mod is None:
        log.warning("livekit-plugins-%s is not installed (pip install -r requirements.txt); "
                    "using LiveKit Inference instead", name)
    return mod is not None


def _make_stt():
    """Deepgram directly with our own key (DEEPGRAM_API_KEY), else through LiveKit Inference."""
    model = settings.voice_stt_model.split("/", 1)[-1]          # "deepgram/nova-3" -> "nova-3"
    if settings.deepgram_api_key:
        if _has_plugin("deepgram"):
            return _deepgram.STT(model=model, language=settings.voice_stt_language, api_key=settings.deepgram_api_key)
    return inference.STT(model=settings.voice_stt_model, language=settings.voice_stt_language)


def _make_tts():
    """Own keys first: Cartesia (CARTESIA_API_KEY) or Deepgram Aura (DEEPGRAM_API_KEY); else LiveKit Inference."""
    provider, _, model = settings.voice_tts_model.partition("/")
    if settings.deepgram_api_key and provider == "deepgram" and _has_plugin("deepgram"):
        # VOICE_TTS_MODEL=deepgram/aura-2 with VOICE_TTS_VOICE=<voice name> -> model id "aura-2-<voice>-en"
        voice = settings.voice_tts_voice or "thalia"
        model_id = voice if voice.startswith("aura") else f"{model or 'aura-2'}-{voice}-en"
        return _deepgram.TTS(model=model_id, api_key=settings.deepgram_api_key)
    if settings.cartesia_api_key and provider == "cartesia" and _has_plugin("cartesia"):
        kw = {"model": model or "sonic-3", "api_key": settings.cartesia_api_key}
        if settings.voice_tts_voice:
            kw["voice"] = settings.voice_tts_voice
        if settings.voice_tts_language:
            kw["language"] = settings.voice_tts_language
        return _cartesia.TTS(**kw)
    tts_kw = {"model": settings.voice_tts_model}
    if settings.voice_tts_voice:
        tts_kw["voice"] = settings.voice_tts_voice
    if settings.voice_tts_language:
        tts_kw["language"] = settings.voice_tts_language
    return inference.TTS(**tts_kw)


def prewarm(proc: JobProcess) -> None:
    proc.userdata["vad"] = _make_vad()


async def entrypoint(ctx: JobContext) -> None:
    meta = {}
    try:
        meta = json.loads(ctx.job.metadata or "{}")
    except ValueError:
        pass
    await ctx.connect()
    if meta.get("direction") == "outbound":
        try:   # the dialled phone joins as a participant while it rings; a failed dial never joins
            participant = await asyncio.wait_for(ctx.wait_for_participant(), timeout=ANSWER_TIMEOUT)
        except asyncio.TimeoutError:
            log.info("[%s] the call never connected", ctx.room.name)
            await _callback_result(meta, answered=False)
            await _close_room(ctx)
            return
    else:
        participant = await ctx.wait_for_participant()
    direction = meta.get("direction") or ("inbound" if participant.kind == SIP else "web")
    call_id = ctx.room.name
    if direction == "inbound":
        phone = phone_line.caller(participant.attributes.get("sip.phoneNumber"))
        line = phone_line.line_for(participant.attributes.get("sip.trunkPhoneNumber"))
        log.info("incoming call %s from %s on the %s line", call_id, phone, line)
    elif direction == "outbound":
        phone = meta.get("phone")
        log.info("outgoing call %s to %s", call_id, phone)
    else:
        phone = None
        log.info("web call %s", call_id)
    state = CallState(call_id=call_id, phone=phone, direction=direction)

    log.info("speech: stt=%s tts=%s", "deepgram (own key)" if settings.deepgram_api_key else "livekit inference",
             "cartesia (own key)" if settings.cartesia_api_key else "livekit inference")
    session = AgentSession(
        turn_handling={"endpointing": {"min_delay": settings.voice_min_endpoint_delay,
                                       "max_delay": settings.voice_max_endpoint_delay}},
        vad=ctx.proc.userdata.get("vad") or _make_vad(),
        stt=_make_stt(),
        llm=DishaLLM(state),
        tts=_make_tts(),
    )
    state.session = session

    async def _say_safe(text: str) -> None:
        try:
            await session.say(text)
        except RuntimeError:   # session already closing (caller hung up)
            pass

    async def finish_pending() -> None:
        action = state.pending
        state.pending = None
        if not action:
            return
        kind, number = action
        if kind == "end":
            await asyncio.sleep(0.4)
            log.info("[%s] call ended by Disha", call_id)
            try:   # stop listening first, so speech-to-text closes quietly instead of erroring on a dead line
                await session.aclose()
            except Exception:
                pass
            try:
                await ctx.api.room.delete_room(api.DeleteRoomRequest(room=ctx.room.name))
            except Exception:
                log.exception("[%s] could not close the room", call_id)
            return
        if kind == "transfer" and number:
            name = state.extra.get("transfer_name") or await asyncio.to_thread(vt.transfer_target_name, call_id)
            if participant.kind != SIP:   # a browser call cannot be transferred to a phone
                await session.say(f"I've passed this to {name}, who will get in touch with you shortly.")
                return
            try:
                await ctx.api.sip.transfer_sip_participant(api.TransferSIPParticipantRequest(
                    room_name=ctx.room.name, participant_identity=participant.identity,
                    transfer_to=f"tel:{number}", play_dialtone=True))
                log.info("[%s] transferred to %s (%s)", call_id, name, number)
            except Exception as e:
                log.warning("[%s] transfer to %s failed: %s", call_id, number, e)
                if "CALL_ENDED" in str(e) or participant.attributes.get("sip.callStatus") == "hangup":
                    return      # the caller hung up during the transfer: nothing to say to anyone
                if meta.get("callback_id") and state.extra.get("callback_connect"):
                    # callback: the counsellor did not pick up -> tell the student, hang up, try again a bit later
                    try:
                        from . import callbacks
                        await asyncio.to_thread(callbacks.counsellor_missed, meta["callback_id"])
                    except Exception:
                        log.exception("could not reschedule the callback")
                    await _say_safe(vt.CALLBACK_MISSED.format(name=name))
                    state.pending, state.extra["pending_at"] = ("end", None), time.time()
                    return
                await _say_safe(vt.TRANSFER_FAILED.format(name=name))

    async def hangup_watchdog() -> None:
        """Backup for the state event: once Disha has finished her last sentence, carry out the hang-up/transfer.
        Also hangs up at most 20 s after a goodbye, even if the speaking state never settles."""
        while True:
            await asyncio.sleep(0.5)
            if not state.pending:
                continue
            waited = time.time() - state.extra.get("pending_at", time.time())
            if (session.agent_state in ("listening", "idle") and waited > 1.5) or waited > 20:
                await finish_pending()

    asyncio.ensure_future(hangup_watchdog())

    @session.on("agent_state_changed")
    def _state_changed(ev) -> None:
        if ev.new_state == "listening" and state.pending:
            asyncio.ensure_future(finish_pending())

    @session.on("user_input_transcribed")
    def _transcribed(ev) -> None:
        if getattr(ev, "is_final", False):
            log.debug("[%s] caller: %s", call_id, ev.transcript)

    await session.start(agent=Agent(instructions="You are Disha, the receptionist of DhishaAI Complete Analytics."),
                        room=ctx.room)

    if direction == "outbound":
        # Wait for the person to pick up (the SIP participant exists while it rings), then open the conversation
        deadline = time.time() + ANSWER_TIMEOUT
        while participant.attributes.get("sip.callStatus") not in ("active", "hangup") and time.time() < deadline:
            await asyncio.sleep(0.3)
        if participant.attributes.get("sip.callStatus") != "active":
            log.info("[%s] not answered", call_id)
            await _callback_result(meta, answered=False)
            await _close_room(ctx)
            return
        await _callback_result(meta, answered=True)
        counsellor, c_phone = meta.get("counsellor", ""), meta.get("counsellor_phone", "")
        first = vt.opening_line(meta.get("name", ""), meta.get("reason", ""), counsellor if c_phone else "")
        await asyncio.to_thread(vt.note_opening, call_id, phone or "", meta.get("name", ""), first)
        if counsellor and c_phone:
            # "you had scheduled a call back to talk to X, connecting you" -> transfer as soon as the line is spoken
            state.extra.update(transfer_name=counsellor, callback_connect=True)
            await session.say(first, allow_interruptions=False)
            state.pending, state.extra["pending_at"] = ("transfer", c_phone), time.time()
            return
    else:
        first = vt.GREETING
    await session.say(first, allow_interruptions=True)


def main() -> None:
    if not (settings.livekit_url and settings.livekit_api_key and settings.livekit_api_secret):
        raise SystemExit("Set LIVEKIT_URL, LIVEKIT_API_KEY and LIVEKIT_API_SECRET in disha-api/.env first "
                         "(LiveKit Cloud -> Settings -> Keys).")
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, prewarm_fnc=prewarm, agent_name=settings.voice_agent_name,
                              ws_url=settings.livekit_url, api_key=settings.livekit_api_key,
                              api_secret=settings.livekit_api_secret))


if __name__ == "__main__":
    main()
