"""Turns a call recording into a speaker-labelled transcript.

Two sources:
- Twilio (recording URL): dual channel, channel 1 = customer, channel 2 = employee.
- The garage's own PBX (Option A, FreePBX/Asterisk): the PBX uploads a stereo WAV,
  stored on disk and referenced as "local:<path>"; left = customer, right = employee.

Each channel is transcribed separately, so every sentence is attributed to the right
person, then the segments are merged in time order. Mono files (voicemail) = customer.
"""
import array
import io
import logging
import wave
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.config import get_settings

log = logging.getLogger("voltcare.transcriber")
settings = get_settings()


class TranscriptionError(RuntimeError):
    pass


@dataclass
class Segment:
    role: str  # caller | employee
    start: float
    text: str


def wav_channels(wav_bytes: bytes) -> int:
    try:
        with wave.open(io.BytesIO(wav_bytes)) as w:
            return w.getnchannels()
    except (wave.Error, EOFError) as exc:
        raise TranscriptionError(f"Fichier audio illisible : {exc}") from exc


def download_recording(recording_url: str) -> tuple[bytes, int]:
    """Return (wav bytes, channels): a file uploaded by the PBX, or a Twilio recording."""
    if recording_url.startswith("local:"):
        path = Path(recording_url.removeprefix("local:"))
        if not path.is_file():
            raise TranscriptionError(f"Enregistrement introuvable : {path.name}")
        data = path.read_bytes()
        return data, wav_channels(data)
    auth = (settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
    base = recording_url.removesuffix(".mp3").removesuffix(".wav")
    with httpx.Client(timeout=60, follow_redirects=True) as client:
        r = client.get(f"{base}.wav", params={"RequestedChannels": 2}, auth=auth)
        if r.status_code == 400:  # mono recording (voicemail) -> ask for one channel
            r = client.get(f"{base}.wav", params={"RequestedChannels": 1}, auth=auth)
        if r.status_code != 200:
            raise TranscriptionError(f"Téléchargement de l'enregistrement impossible (HTTP {r.status_code})")
    return r.content, wav_channels(r.content)


def split_stereo(wav_bytes: bytes) -> tuple[bytes, bytes]:
    """Split a 16-bit stereo WAV into two mono WAVs (left, right) with the standard library."""
    with wave.open(io.BytesIO(wav_bytes)) as w:
        if w.getnchannels() != 2 or w.getsampwidth() != 2:
            raise TranscriptionError("Format audio inattendu (stéréo 16 bits attendu)")
        rate, frames = w.getframerate(), w.readframes(w.getnframes())
    samples = array.array("h")
    samples.frombytes(frames)
    out = []
    for ch in (0, 1):
        mono = samples[ch::2]
        buf = io.BytesIO()
        with wave.open(buf, "wb") as m:
            m.setnchannels(1)
            m.setsampwidth(2)
            m.setframerate(rate)
            m.writeframes(mono.tobytes())
        out.append(buf.getvalue())
    return out[0], out[1]


MOCK_LINES = {
    "client": [(1.0, "[TEST] Bonjour, le voyant système hybride de ma Toyota Prius 2012 est allumé, je voudrais un devis."),
               (14.0, "[TEST] D'accord pour demain à 10 heures. Je m'appelle Client Test.")],
    "conseiller": [(6.0, "[TEST] Bonjour, je vous propose un diagnostic gratuit demain à 10 heures à l'atelier."),
                   (19.0, "[TEST] C'est noté, je vous envoie le devis par SMS. Bonne journée.")],
    "message": [(1.0, "[TEST] Bonjour, rappelez-moi pour un devis batterie hybride, merci.")],
}


_local_model = None


def _wav_to_whisper_audio(wav_bytes: bytes):
    """Decode a 16-bit WAV to the mono float32 16 kHz array Whisper expects.
    Done here instead of letting faster-whisper decode with PyAV: PyAV 15+ broke its decoder
    ("open() got an unexpected keyword argument 'metadata_errors'")."""
    import numpy as np

    try:
        with wave.open(io.BytesIO(wav_bytes)) as w:
            channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            frames = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as exc:
        raise TranscriptionError(f"Fichier audio illisible : {exc}") from exc
    if width != 2:
        raise TranscriptionError("Format audio inattendu (16 bits attendu)")
    audio = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    if rate != 16000 and audio.size:
        n = int(round(audio.size * 16000 / rate))
        audio = np.interp(np.linspace(0, audio.size - 1, n), np.arange(audio.size), audio).astype(np.float32)
    return audio


def _local_speech_to_text(wav_bytes: bytes) -> list[tuple[float, str]]:
    """Whisper on this server (faster-whisper). The model is downloaded once, then reused."""
    global _local_model
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise TranscriptionError("Transcription locale non installée : pip install -r requirements-local-stt.txt") from exc
    try:
        if _local_model is None:
            log.info("Loading local Whisper model %s (%s)", settings.LOCAL_WHISPER_MODEL, settings.LOCAL_WHISPER_DEVICE)
            _local_model = WhisperModel(settings.LOCAL_WHISPER_MODEL, device=settings.LOCAL_WHISPER_DEVICE,
                                        compute_type=settings.LOCAL_WHISPER_COMPUTE)
        segments, _info = _local_model.transcribe(
            _wav_to_whisper_audio(wav_bytes), language=settings.TRANSCRIPTION_LANGUAGE or None,
            initial_prompt=settings.TRANSCRIPTION_PROMPT or None, beam_size=5,
            # keep short phrases and pauses: the default silence filter cut parts of the conversation
            vad_filter=True, vad_parameters={"threshold": 0.35, "min_silence_duration_ms": 1000, "speech_pad_ms": 500},
        )
        return [(float(s.start), s.text.strip()) for s in segments if s.text and s.text.strip()]
    except TranscriptionError:
        raise
    except Exception as exc:
        raise TranscriptionError(f"Erreur de transcription locale : {exc}") from exc


def _speech_to_text(wav_bytes: bytes, name: str) -> list[tuple[float, str]]:
    """Return [(start_seconds, text)] using OpenAI speech-to-text (Whisper).

    TRANSCRIPTION_PROVIDER=mock returns a fixed sample conversation marked [TEST], to try the whole
    phone -> report -> email chain without an API key (never use it in production).
    """
    if settings.TRANSCRIPTION_PROVIDER == "mock":
        return MOCK_LINES.get(name, [])
    if settings.TRANSCRIPTION_PROVIDER == "local":
        return _local_speech_to_text(wav_bytes)
    if settings.TRANSCRIPTION_PROVIDER != "openai" or not settings.OPENAI_API_KEY:
        raise TranscriptionError("Transcription non configurée (TRANSCRIPTION_PROVIDER=local, ou openai + OPENAI_API_KEY)")
    import openai

    client = openai.OpenAI(api_key=settings.OPENAI_API_KEY, timeout=120)
    try:
        resp = client.audio.transcriptions.create(
            model=settings.OPENAI_TRANSCRIBE_MODEL,
            file=(f"{name}.wav", wav_bytes, "audio/wav"),
            response_format="verbose_json",
            **({"language": settings.TRANSCRIPTION_LANGUAGE} if settings.TRANSCRIPTION_LANGUAGE else {}),
            **({"prompt": settings.TRANSCRIPTION_PROMPT} if settings.TRANSCRIPTION_PROMPT else {}),
        )
    except Exception as exc:
        raise TranscriptionError(f"Erreur de transcription : {exc}") from exc
    segments = getattr(resp, "segments", None) or []
    if not segments:
        text = (getattr(resp, "text", "") or "").strip()
        return [(0.0, text)] if text else []
    out = []
    for s in segments:
        start = s["start"] if isinstance(s, dict) else s.start
        text = (s["text"] if isinstance(s, dict) else s.text).strip()
        if text:
            out.append((float(start), text))
    return out


def _merge_close(segments: list[Segment]) -> list[Segment]:
    """Join consecutive segments of the same speaker into one message."""
    merged: list[Segment] = []
    for seg in segments:
        if merged and merged[-1].role == seg.role:
            merged[-1].text += " " + seg.text
        else:
            merged.append(Segment(seg.role, seg.start, seg.text))
    return merged


def transcribe_recording(recording_url: str, customer_only: bool = False, merge: bool = True) -> list[Segment]:
    """customer_only: voicemail left on the PBX (the other channel only holds the greeting).
    merge=False keeps one segment per sentence (garage mobile recordings: speakers assigned afterwards)."""
    wav, channels = download_recording(recording_url)
    if channels == 2 and customer_only:
        customer, _ = split_stereo(wav)
        segs = [Segment("caller", t, x) for t, x in _speech_to_text(customer, "message")]
    elif channels == 2:
        customer, employee = split_stereo(wav)
        segs = [Segment("caller", t, x) for t, x in _speech_to_text(customer, "client")]
        segs += [Segment("employee", t, x) for t, x in _speech_to_text(employee, "conseiller")]
    else:
        segs = [Segment("caller", t, x) for t, x in _speech_to_text(wav, "message")]
    segs.sort(key=lambda s: s.start)
    return _merge_close(segs) if merge else segs
