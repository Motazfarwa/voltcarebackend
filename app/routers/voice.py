"""Twilio Voice webhooks: the customer talks to an employee, the AI listens.

Call flow
---------
1. Customer dials the shop's Twilio number   -> POST /api/voice/incoming
   We create a CallSession, play a short recording notice, then <Dial> the
   employee phone(s) with a DUAL-CHANNEL recording (customer and employee on
   separate tracks).
2. The <Dial> ends                           -> POST /api/voice/dial-complete
   - answered: nothing else to do, the call is over.
   - not answered: the customer can leave a voicemail (<Record>), or the call
     is marked "missed".
3. The recording is ready                    -> POST /api/voice/recording
   In the background: download the WAV, transcribe each channel (who said what),
   store the transcript, analyse it with the LLM, save the report and EMAIL IT
   TO THE MANAGER.
4. The call is over                          -> POST /api/voice/status
   Saves the duration; a missed call (no recording) is reported right away.
"""
import logging
import threading
import time
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response  # noqa: F401
from sqlalchemy import select
from sqlalchemy.orm import Session
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import Dial, VoiceResponse

from app.config import get_settings
from app.database import SessionLocal, get_db
from app.models import CallSession
from app.services.call_analyzer import process_finished_call

log = logging.getLogger("voltcare.voice")
settings = get_settings()
router = APIRouter(prefix="/api/voice", tags=["voice (Twilio)"])

VOICEMAIL_PROMPT = ("Nos conseillers sont tous occupés. Laissez votre nom, votre véhicule et la raison de votre appel "
                    "après le bip, nous vous rappelons très vite.")
GOODBYE = "Merci, votre message a bien été enregistré. À très bientôt."


# ------------------------------------------------------------------ helpers
async def twilio_form(request: Request) -> dict:
    """Read Twilio's form body and verify the X-Twilio-Signature header."""
    form = dict(await request.form())
    if settings.TWILIO_VALIDATE_SIGNATURE and settings.TWILIO_AUTH_TOKEN:
        url = settings.PUBLIC_BASE_URL.rstrip("/") + request.url.path
        if request.url.query:
            url += "?" + request.url.query
        signature = request.headers.get("X-Twilio-Signature", "")
        if not RequestValidator(settings.TWILIO_AUTH_TOKEN).validate(url, form, signature):
            log.warning("Invalid Twilio signature for %s", url)
            raise HTTPException(403, "Invalid Twilio signature")
    return form


def twiml(resp: VoiceResponse) -> Response:
    return Response(content=str(resp), media_type="application/xml")


def _url(path: str) -> str:
    return settings.PUBLIC_BASE_URL.rstrip("/") + path


def _say(resp: VoiceResponse, text: str) -> None:
    resp.say(text, voice=settings.AGENT_VOICE, language=settings.twilio_language)


def _get_call(db: Session, sid: str) -> CallSession | None:
    return db.scalar(select(CallSession).where(CallSession.call_sid == sid))


def _finish(db: Session, call: CallSession, status: str | None = None, duration: int | None = None) -> None:
    if call.ended_at is None:
        call.ended_at = datetime.now(timezone.utc)
    if status:
        call.status = status
    if duration is not None:
        call.duration_seconds = duration
    elif call.started_at and call.duration_seconds is None:
        started = call.started_at if call.started_at.tzinfo else call.started_at.replace(tzinfo=timezone.utc)
        call.duration_seconds = int((call.ended_at - started).total_seconds())
    db.commit()


def _voicemail(resp: VoiceResponse) -> None:
    _say(resp, VOICEMAIL_PROMPT)
    resp.record(
        max_length=120,
        play_beep=True,
        timeout=6,
        action=_url("/api/voice/voicemail-done"),
        recording_status_callback=_url("/api/voice/recording"),
        recording_status_callback_event="completed",
    )


def _report_if_no_voicemail(call_id: int, wait_seconds: int = 90) -> None:
    """If the caller hung up before leaving a message, report it as a missed call."""
    time.sleep(wait_seconds)
    db = SessionLocal()
    try:
        call = db.get(CallSession, call_id)
        if call and not call.recording_url and not call.report:
            call.status = "missed"
            db.commit()
            process_finished_call(call_id)
    finally:
        db.close()


# ------------------------------------------------------------------ webhooks
@router.post("/incoming")
async def incoming_call(request: Request, db: Session = Depends(get_db)):
    form = await twilio_form(request)
    sid = form.get("CallSid", "")
    if not _get_call(db, sid):
        db.add(CallSession(call_sid=sid, channel="phone", from_number=form.get("From", ""), to_number=form.get("To", "")))
        db.commit()

    resp = VoiceResponse()
    _say(resp, settings.RECORDING_NOTICE)
    numbers = settings.employee_numbers
    if not numbers:
        _voicemail(resp)
        return twiml(resp)
    dial = Dial(
        record="record-from-answer-dual",
        recording_status_callback=_url("/api/voice/recording"),
        recording_status_callback_event="completed",
        action=_url("/api/voice/dial-complete"),
        timeout=settings.DIAL_TIMEOUT,
        caller_id=form.get("From") or None,  # the employee sees the customer's number
    )
    for n in numbers:
        dial.number(n)
    resp.append(dial)
    return twiml(resp)


@router.post("/dial-complete")
async def dial_complete(request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    form = await twilio_form(request)
    call = _get_call(db, form.get("CallSid", ""))
    resp = VoiceResponse()
    status = form.get("DialCallStatus", "")
    if call and status == "completed":
        call.answered = True
        call.employee_number = form.get("DialCallTo", "") or call.employee_number
        db.commit()
        resp.hangup()
        return twiml(resp)
    # nobody answered (no-answer, busy, failed, canceled)
    if settings.VOICEMAIL_ENABLED:
        if call:
            call.status = "voicemail"
            db.commit()
            threading.Thread(target=_report_if_no_voicemail, args=(call.id,), daemon=True).start()
        _voicemail(resp)
    else:
        if call:
            call.status = "missed"
            db.commit()
        _say(resp, "Nos conseillers sont occupés, nous vous rappelons dès que possible. Au revoir.")
        resp.hangup()
    return twiml(resp)


@router.post("/voicemail-done")
async def voicemail_done(request: Request):
    await twilio_form(request)
    resp = VoiceResponse()
    _say(resp, GOODBYE)
    resp.hangup()
    return twiml(resp)


@router.post("/recording")
async def recording_ready(request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    """RecordingStatusCallback: the audio is ready -> transcribe, analyse, email (in the background)."""
    form = await twilio_form(request)
    call = _get_call(db, form.get("CallSid", ""))
    if call and form.get("RecordingStatus", "completed") == "completed" and form.get("RecordingUrl"):
        call.recording_url = form["RecordingUrl"]
        call.recording_sid = form.get("RecordingSid")
        call.recording_channels = int(form.get("RecordingChannels") or 0)
        if form.get("RecordingDuration", "").isdigit() and not call.duration_seconds:
            call.duration_seconds = int(form["RecordingDuration"])
        db.commit()
        background.add_task(process_finished_call, call.id, True)
    return Response(status_code=204)


@router.post("/status")
async def call_status(request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    """Configure this URL as 'Call status changes' on the Twilio number."""
    form = await twilio_form(request)
    call = _get_call(db, form.get("CallSid", ""))
    status = form.get("CallStatus", "")
    if call and status in ("completed", "busy", "failed", "no-answer", "canceled"):
        duration = int(form["CallDuration"]) if form.get("CallDuration", "").isdigit() else None
        new_status = call.status if call.status in ("voicemail", "missed") else ("completed" if status == "completed" else "failed")
        _finish(db, call, new_status, duration)
        if call.status == "missed" and not call.report:
            background.add_task(process_finished_call, call.id)
    return Response(status_code=204)
