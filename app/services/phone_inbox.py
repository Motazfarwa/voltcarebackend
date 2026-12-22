"""Option C – calls recorded by the garage's own mobile phone (no PBX, no box).

The phone's built-in call recorder (Samsung "Auto record calls", Xiaomi…) saves one audio file per
call. A sync app (FolderSync, over SFTP/FTP) copies each new file into PHONE_INBOX_DIR, or anything
can POST it to /api/pbx/phone-recordings. For every file we:

  1. read the caller number and time from the file name (Samsung / Xiaomi / generic formats),
  2. convert the audio (m4a, mp3, amr, ogg, wav…) to a 16 kHz mono WAV in RECORDINGS_DIR,
  3. create the CallSession (status "completed": somebody answered, there is a conversation),
  4. run the usual pipeline: transcription -> speakers split by the AI -> report -> email.

Both voices are on one track here, so after transcription the AI decides who is the client and who
is the garage (see call_analyzer.assign_speakers).
"""
import hashlib
import io
import logging
import re
import threading
import time
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.config import get_settings
from app.database import SessionLocal
from app.models import CallSession

log = logging.getLogger("voltcare.phone")
AUDIO_EXT = {".m4a", ".mp3", ".amr", ".3gp", ".ogg", ".opus", ".aac", ".wav", ".mp4", ".awb", ".flac"}
SID_PREFIX = "mobile-"


class PhoneRecordingError(ValueError):
    pass


# ---------------------------------------------------------------- file name -> number, time, name
_NOISE = re.compile(r"(?i)\b(call ?recording|enregistrement( d'appel| d’appel)?|call ?record|record(ing)?|"
                    r"appel|call|tel|phone)\b")


def parse_filename(name: str, tz: str) -> dict:
    """'Call recording +21698123456_241125_143522.m4a' -> number, started_at, contact name."""
    stem = Path(name).stem
    started = None
    for pat, fmt in ((r"(?<!\d)(\d{14})(?!\d)", "%Y%m%d%H%M%S"),          # Xiaomi 20241125143522
                     (r"(?<!\d)(\d{8})[_ -](\d{6})(?!\d)", "%Y%m%d%H%M%S"),  # 20241125_143522
                     (r"(?<!\d)(\d{6})[_ -](\d{6})(?!\d)", "%y%m%d%H%M%S"),  # Samsung 241125_143522
                     (r"(?<!\d)(\d{6})[_ -](\d{4})(?!\d)", "%y%m%d%H%M")):   # 241125_1435
        m = re.search(pat, stem)
        if not m:
            continue
        try:
            local = datetime.strptime("".join(m.groups()), fmt).replace(tzinfo=ZoneInfo(tz))
        except ValueError:
            continue
        started = local.astimezone(timezone.utc)
        stem = stem[:m.start()] + " " + stem[m.end():]
        break
    number = ""
    inside = re.search(r"\(([+\d][\d \-]{6,})\)", stem)  # Xiaomi: "Ali(+21698123456)"
    cand = [inside.group(1)] if inside else re.findall(r"\+?\d[\d \-]{6,}\d", stem)
    for c in cand:
        digits = re.sub(r"[^\d+]", "", c)
        if 8 <= len(digits.lstrip("+")) <= 15:
            number = digits
            stem = stem.replace(c, " ")
            break
    contact = _NOISE.sub(" ", re.sub(r"[()_\[\]]", " ", stem))
    contact = re.sub(r"\s+", " ", contact).strip(" -")
    return {"number": number, "started_at": started, "contact": contact[:80]}


# ---------------------------------------------------------------- any audio -> 16 kHz mono WAV
def to_wav(data: bytes) -> tuple[bytes, float]:
    """Decode with PyAV (bundled with faster-whisper) -> 16-bit 16 kHz mono WAV, duration (s)."""
    import av  # noqa: PLC0415

    try:
        pcm = bytearray()
        with av.open(io.BytesIO(data)) as container:
            stream = next((s for s in container.streams if s.type == "audio"), None)
            if stream is None:
                raise PhoneRecordingError("Aucune piste audio dans le fichier")
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            for frame in container.decode(stream):
                for out in resampler.resample(frame):
                    pcm += bytes(out.planes[0])[: out.samples * 2]
            for out in resampler.resample(None):
                pcm += bytes(out.planes[0])[: out.samples * 2]
    except PhoneRecordingError:
        raise
    except Exception as exc:
        raise PhoneRecordingError(f"Fichier audio illisible : {exc}") from exc
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(bytes(pcm))
    return buf.getvalue(), len(pcm) / 2 / 16000


# ---------------------------------------------------------------- one file -> one call
def ingest(data: bytes, filename: str, site: str | None = None, number: str = "",
           started_at: datetime | None = None) -> tuple[int | None, str]:
    """Store one phone recording as a call and return (call id, status). Safe to repeat (dedup by content)."""
    from app.routers.pbx import normalize_number  # noqa: PLC0415 (avoid import cycle)

    s = get_settings()
    site = site if site in s.sites else (s.PHONE_SITE if s.PHONE_SITE in s.sites else s.default_site)
    sid = SID_PREFIX + hashlib.sha256(data).hexdigest()[:24]
    db = SessionLocal()
    try:
        existing = db.scalar(select(CallSession).where(CallSession.call_sid == sid))
        if existing:
            return existing.id, "duplicate"
        meta = parse_filename(filename, s.PHONE_TIMEZONE)
        wav, seconds = to_wav(data)
        if seconds < s.PHONE_MIN_SECONDS:
            return None, "too_short"
        folder = Path(s.RECORDINGS_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        path = (folder / f"{sid}.wav").resolve()
        path.write_bytes(wav)
        started = started_at or meta["started_at"] or datetime.now(timezone.utc) - timedelta(seconds=seconds)
        call = CallSession(
            site=site, call_sid=sid, channel="phone",
            from_number=normalize_number(number or meta["number"]),
            to_number=s.PHONE_NUMBER, status="completed", answered=True,
            employee_number=s.PHONE_AGENT_NAME[:50],
            recording_sid=f"contact:{meta['contact']}"[:64] if meta["contact"] and not (number or meta["number"]) else None,
            recording_url=f"local:{path}", recording_channels=1, transcript_status="pending",
            started_at=started, ended_at=started + timedelta(seconds=seconds), duration_seconds=int(seconds),
        )
        db.add(call)
        db.commit()
        log.info("Phone recording %s -> call %s (%s, %ss, site %s)", filename, call.id,
                 call.from_number or meta["contact"] or "?", int(seconds), site)
        return call.id, "created"
    finally:
        db.close()


def process(call_id: int) -> None:
    from app.services.call_analyzer import process_finished_call  # noqa: PLC0415

    process_finished_call(call_id, True)


# ---------------------------------------------------------------- inbox folder watcher
STATE_FILE = "_deja_traites.json"


def _scan(inbox: Path) -> None:
    """Files stay where the phone put them (a one-way sync app would upload them again if they
    disappeared); the ones already handled are listed in STATE_FILE (path -> size)."""
    import json

    state_path = inbox / STATE_FILE
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    old = {inbox / "_traites", inbox / "_erreurs"}  # folders of earlier versions
    now = time.time()
    changed = False
    for f in sorted(inbox.rglob("*")):
        if not f.is_file() or f.suffix.lower() not in AUDIO_EXT or old & set(f.parents):
            continue
        st = f.stat()
        rel = f.relative_to(inbox).as_posix()
        if state.get(rel) == st.st_size or now - st.st_mtime < 20:  # done, or still being copied
            continue
        site = rel.split("/")[0] if "/" in rel else None
        try:
            mtime = datetime.fromtimestamp(st.st_mtime, timezone.utc)
            call_id, status = ingest(f.read_bytes(), f.name, site=site)
            if call_id and status == "created":
                # the file time is when the call ENDED: only a fallback when the name has no time
                if not parse_filename(f.name, get_settings().PHONE_TIMEZONE)["started_at"]:
                    _fix_start(call_id, mtime)
                process(call_id)
        except PhoneRecordingError as exc:
            log.warning("Phone recording %s rejected: %s", f.name, exc)
        except Exception:
            log.exception("Phone recording %s: unexpected error, will retry", f.name)
            continue
        state[rel] = st.st_size
        changed = True
        state_path.write_text(json.dumps(state, indent=0), encoding="utf-8")  # after each file: survives a crash
    if changed:
        log.info("Phone inbox: %s recordings handled so far", len(state))


def _fix_start(call_id: int, ended: datetime) -> None:
    db = SessionLocal()
    try:
        call = db.get(CallSession, call_id)
        if call and call.duration_seconds:
            call.started_at = ended - timedelta(seconds=call.duration_seconds)
            call.ended_at = ended
            db.commit()
    finally:
        db.close()


def start_watcher() -> threading.Event | None:
    """Background thread scanning PHONE_INBOX_DIR every 15 s. Returns the stop event."""
    s = get_settings()
    if not s.PHONE_INBOX_DIR:
        return None
    inbox = Path(s.PHONE_INBOX_DIR).resolve()
    inbox.mkdir(parents=True, exist_ok=True)
    for slug in s.sites:
        (inbox / slug).mkdir(exist_ok=True)
    stop = threading.Event()

    def loop():
        log.info("Watching %s for phone call recordings", inbox)
        while not stop.is_set():
            try:
                _scan(inbox)
            except Exception:
                log.exception("Phone inbox scan failed")
            stop.wait(15)

    threading.Thread(target=loop, name="phone-inbox", daemon=True).start()
    return stop
