"""Thin wrapper around the LLM provider (Anthropic Claude, OpenAI, or an offline mock).

Usage:
    text = llm.complete(system="...", messages=[{"role": "user", "content": "..."}], kind="chat")
`kind` = "chat"     -> fast model, used live during phone calls (low latency matters)
`kind` = "analysis" -> stronger model, used once after the call to write the report
"""
import json
import logging
import re

from app.config import get_settings

log = logging.getLogger("voltcare.llm")
settings = get_settings()


class LLMError(RuntimeError):
    pass


def _normalize(messages: list[dict]) -> list[dict]:
    """Providers require alternating roles that start with 'user'. Merge / pad as needed."""
    out: list[dict] = []
    for m in messages:
        role = "assistant" if m["role"] == "assistant" else "user"
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n" + m["content"]
        else:
            out.append({"role": role, "content": m["content"]})
    if not out or out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": "(Début de la conversation)"})
    return out


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def _gemini(system: str, msgs: list[dict], kind: str, max_tokens: int) -> str:
    """Google Gemini (native API, free tier). Busy (429/503), retired (404) or slow models are skipped:
    the next model of GEMINI_FALLBACK_MODELS is tried. A live chat gets one quick try only."""
    import time

    import httpx

    first = settings.GEMINI_CHAT_MODEL if kind == "chat" else settings.GEMINI_ANALYSIS_MODEL
    models = list(dict.fromkeys([first, *[m.strip() for m in settings.GEMINI_FALLBACK_MODELS.split(",") if m.strip()]]))
    rounds, timeout = (1, 12.0) if kind == "chat" else (3, 90.0)
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                     for m in msgs],
        # recent Gemini models "think" before answering and that counts in the output budget
        "generationConfig": {"maxOutputTokens": max_tokens + 4096, "temperature": 0.3},
    }
    errors = []
    for attempt in range(rounds):
        for model in models:
            try:
                r = httpx.post(GEMINI_URL.format(model=model), headers={"x-goog-api-key": settings.GEMINI_API_KEY},
                               json=body, timeout=timeout)
            except httpx.HTTPError as exc:
                errors.append(f"{model}: {type(exc).__name__}")
                continue
            if r.status_code == 200:
                parts = ((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
                if text:
                    return text
                errors.append(f"{model}: empty answer")
                continue
            msg = (r.json().get("error", {}).get("message", "") if "json" in r.headers.get("content-type", "") else r.text)
            errors.append(f"{model}: HTTP {r.status_code} {msg[:80]}")
            if r.status_code in (400, 401, 403) and "API key" in msg:
                raise LLMError(f"Clé Gemini refusée : {msg[:200]}")
        if attempt + 1 < rounds:
            time.sleep(20 * (attempt + 1))  # Google "high demand" spikes are usually short
    raise LLMError("Gemini indisponible : " + " | ".join(errors[-4:]))


class LLM:
    def __init__(self) -> None:
        self.provider = settings.LLM_PROVIDER.lower()
        self._anthropic = None
        self._openai = None
        if self.provider == "anthropic":
            if not settings.ANTHROPIC_API_KEY:
                log.warning("ANTHROPIC_API_KEY missing -> falling back to mock LLM")
                self.provider = "mock"
            else:
                import anthropic

                self._anthropic = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, timeout=12.0)
        elif self.provider == "gemini":
            if not settings.GEMINI_API_KEY:
                log.warning("GEMINI_API_KEY missing -> falling back to mock LLM")
                self.provider = "mock"
        elif self.provider == "openai":
            if not settings.OPENAI_API_KEY:
                log.warning("OPENAI_API_KEY missing -> falling back to mock LLM")
                self.provider = "mock"
            else:
                import openai

                self._openai = openai.OpenAI(api_key=settings.OPENAI_API_KEY, timeout=12.0)

    @property
    def is_mock(self) -> bool:
        return self.provider == "mock"

    def complete(self, system: str, messages: list[dict], kind: str = "chat", max_tokens: int = 400) -> str:
        msgs = _normalize(messages)
        try:
            if self.provider == "anthropic":
                model = settings.ANTHROPIC_CHAT_MODEL if kind == "chat" else settings.ANTHROPIC_ANALYSIS_MODEL
                resp = self._anthropic.messages.create(
                    model=model, max_tokens=max_tokens, system=system, messages=msgs,
                    timeout=12.0 if kind == "chat" else 90.0,  # a full call report takes longer than a chat reply
                )
                return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
            if self.provider == "gemini":
                return _gemini(system, msgs, kind, max_tokens)
            if self.provider == "openai":
                model = settings.OPENAI_CHAT_MODEL if kind == "chat" else settings.OPENAI_ANALYSIS_MODEL
                resp = self._openai.chat.completions.create(
                    model=model,
                    max_tokens=max_tokens,
                    messages=[{"role": "system", "content": system}, *msgs],
                )
                return (resp.choices[0].message.content or "").strip()
        except Exception as exc:  # network error, rate limit, bad key...
            log.exception("LLM call failed")
            raise LLMError(str(exc)) from exc
        raise LLMError("mock provider has no completion")


def extract_json(text: str) -> dict | None:
    """Pull the first JSON object out of a model answer (tolerates ```json fences)."""
    if not text:
        return None
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


_llm: LLM | None = None


def get_llm() -> LLM:
    global _llm
    if _llm is None:
        _llm = LLM()
    return _llm
