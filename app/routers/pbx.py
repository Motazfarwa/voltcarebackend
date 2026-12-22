"""Option A – the garage's own phone system (FreePBX / Asterisk) hands each finished call to VoltCare.

The PBX records every call in stereo (left = customer, right = employee), then its upload
script (pbx/voltcare-upload) POSTs the file here with the call details. Only outgoing HTTPS
from the garage is needed: no public IP, no webhook into the garage.

    POST /api/pbx/calls   multipart, header X-PBX-Token
    GET  /api/pbx/ping    header X-PBX-Token  -> checks the token from the PBX
"""
import hmac
import logging
import re
import wave
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Header, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import CallSession
from app.services.call_analyzer import process_finished_call

log = logging.getLogger("voltcare.pbx")
router = APIRouter(prefix="/api/pbx", tags=["pbx"])
MAX_UPLOAD = 200 * 1024 * 1024  # 200 MB ≈ 3 h of 8 kHz stereo


def _check_token(token: str) -> None:
    s = get_settings()
    if not s.PBX_TOKEN:
        raise HTTPException(503, "PBX_TOKEN n'est pas configuré sur le serveur VoltCare")
    if not hmac.compare_digest(token or "", s.PBX_TOKEN):
        raise HTTPException(401, "Jeton PBX invalide")


def normalize_number(raw: str) -> str:
    """Caller ID as received from the line -> E.164 when possible (+216XXXXXXXX)."""
    raw = (raw or "").strip()
    if not raw or raw.lower() in ("anonymous", "unknown", "restricted", "private"):
        return ""
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return ""
    cc = get_settings().PBX_COUNTRY_CODE
    if raw.startswith("+"):
        return "+" + digits
    if digits.startswith("00"):
        return "+" + digits[2:]
    if cc and digits.startswith(cc) and len(digits) > 8 + len(cc) - 1:
        return "+" + digits
    if cc == "216" and len(digits) == 8:
        return "+216" + digits
    if cc and digits.startswith("0") and len(digits) > 8:  # national prefix (e.g. France 06…)
        return f"+{cc}{digits[1:]}"
    return digits


def _agent_label(agent: str) -> str:
    ext = re.sub(r"\D", "", (agent or "").split("@")[0].split("/")[-1])
    if not ext:
        return ""
    name = get_settings().pbx_agents.get(ext)
    return f"{name} (poste {ext})" if name else f"poste {ext}"


@router.get("/ping")
def ping(x_pbx_token: str = Header("")):
    _check_token(x_pbx_token)
    return {"ok": True, "app": get_settings().APP_NAME}


@router.post("/calls", status_code=202)
async def receive_call(
    background: BackgroundTasks,
    x_pbx_token: str = Header(""),
    call_id: str = Form(..., max_length=64),
    caller: str = Form(""),
    did: str = Form(""),
    status: str = Form(""),          # Asterisk DIALSTATUS: ANSWER, NOANSWER, BUSY, CANCEL, CHANUNAVAIL…
    agent: str = Form(""),           # extension that answered (DIALEDPEERNUMBER)
    answered_seconds: int = Form(0),  # ANSWEREDTIME
    started_at: int = Form(0),       # epoch seconds
    duration: int = Form(0),
    recording: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    _check_token(x_pbx_token)
    if not re.fullmatch(r"[A-Za-z0-9._-]+", call_id):
        raise HTTPException(400, "call_id invalide")
    sid = f"pbx-{call_id}"
    existing = db.scalar(select(CallSession).where(CallSession.call_sid == sid))
    if existing:  # the PBX retries until it gets a 2xx: never create the call twice
        return {"id": existing.id, "duplicate": True}

    s = get_settings()
    path, channels = None, 0
    if recording is not None and recording.filename:
        data = await recording.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "Enregistrement trop volumineux")
        if data:
            try:
                with wave.open(BytesIO(data)) as w:
                    channels = w.getnchannels()
            except (wave.Error, EOFError):
                raise HTTPException(400, "L'enregistrement doit être un fichier WAV")
            folder = Path(s.RECORDINGS_DIR)
            folder.mkdir(parents=True, exist_ok=True)
            path = (folder / f"{sid}.wav").resolve()
            path.write_bytes(data)

    answered = status.upper() == "ANSWER" or answered_seconds > 0
    if answered:
        call_status = "completed"
    elif path:
        call_status = "voicemail"  # becomes "missed" if nobody speaks on the recording
    else:
        call_status = "missed"
    started = datetime.fromtimestamp(started_at, timezone.utc) if started_at > 0 else datetime.now(timezone.utc)
    talk = answered_seconds if answered and answered_seconds > 0 else duration

    did_key = re.sub(r"\D", "", did)[-8:]
    call = CallSession(
        site=s.pbx_did_sites.get(did_key, s.default_site) if did_key else s.default_site,
        call_sid=sid, channel="phone", from_number=normalize_number(caller), to_number=normalize_number(did) or did,
        status=call_status, answered=answered, employee_number=_agent_label(agent) if answered else "",
        recording_url=f"local:{path}" if path else None, recording_channels=channels,
        transcript_status="pending" if path else "none",
        started_at=started, ended_at=started + timedelta(seconds=max(duration, 0)), duration_seconds=max(talk, 0) or None,
    )
    db.add(call)
    db.commit()
    log.info("PBX call %s from %s: %s (%s)", call.id, call.from_number or "?", call_status, call.employee_number or "-")
    background.add_task(process_finished_call, call.id, bool(path))
    return {"id": call.id, "status": call_status}


@router.post("/phone-recordings", status_code=202)
async def receive_phone_recording(
    background: BackgroundTasks,
    recording: UploadFile = File(...),
    x_pbx_token: str = Header(""),
    token: str = "",                 # ?token=... for phone apps that cannot set headers
    site: str = Form(""),
    caller: str = Form(""),
):
    """A call recorded by the garage mobile phone (one audio file: m4a, mp3, amr, wav...)."""
    from app.services import phone_inbox

    _check_token(x_pbx_token or token)
    data = await recording.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Enregistrement trop volumineux")
    try:
        call_id, status = phone_inbox.ingest(data, recording.filename or "appel.m4a", site=site or None, number=caller)
    except phone_inbox.PhoneRecordingError as exc:
        raise HTTPException(400, str(exc)) from exc
    if status == "created":
        background.add_task(phone_inbox.process, call_id)
    return {"id": call_id, "status": status}
