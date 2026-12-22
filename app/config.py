from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables / the .env file."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # General
    APP_NAME: str = "VoltCare"
    # The websites sharing this backend and database: slug=Display name (first = default)
    SITES: str = "voltcare=VoltCare,hybervolt=HyberVolt,bsdepower=BsdEpower"
    ENVIRONMENT: str = "development"
    PUBLIC_BASE_URL: str = "http://localhost:8000"
    CORS_ORIGINS: str = "http://localhost:5173,http://localhost:5174,http://localhost:5175"
    FRONTEND_URL: str = "http://localhost:5173"  # links to the dashboard in report emails

    # Database
    DATABASE_URL: str = "postgresql+psycopg2://voltcare:voltcare@localhost:5432/voltcare"

    # Auth
    JWT_SECRET: str = "change-me"
    JWT_EXPIRE_MINUTES: int = 720
    ADMIN_EMAIL: str = "admin@voltcare.fr"
    ADMIN_PASSWORD: str = "ChangeMe123!"

    # LLM
    LLM_PROVIDER: str = "mock"  # gemini (free) | anthropic | openai | mock
    GEMINI_API_KEY: str = ""     # free key: https://aistudio.google.com/apikey
    GEMINI_CHAT_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_ANALYSIS_MODEL: str = "gemini-3.5-flash"
    # tried in this order when the main model is busy (Google "high demand") or retired
    GEMINI_FALLBACK_MODELS: str = "gemini-3.5-flash,gemini-flash-latest,gemini-3.5-flash-lite,gemini-flash-lite-latest"
    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_CHAT_MODEL: str = "claude-haiku-5-5"
    ANTHROPIC_ANALYSIS_MODEL: str = "claude-sonnet-5-5"
    OPENAI_API_KEY: str = ""
    OPENAI_CHAT_MODEL: str = "gpt-4o-mini"
    OPENAI_ANALYSIS_MODEL: str = "gpt-4o"

    # Phone calls: customer <-> employee, the AI listens (recording) and reports
    EMPLOYEE_NUMBERS: str = ""  # comma separated E.164 numbers, rung together
    DIAL_TIMEOUT: int = 25
    RECORDING_NOTICE: str = "Bonjour et bienvenue chez VoltCare. Cet appel est enregistré pour assurer un meilleur suivi de votre demande. Nous vous mettons en relation avec un conseiller."
    VOICEMAIL_ENABLED: bool = True
    TRANSCRIPTION_PROVIDER: str = "openai"  # openai | local | mock
    # local = Whisper running on this server (pip install -r requirements-local-stt.txt), no API key
    LOCAL_WHISPER_MODEL: str = "small"  # tiny | base | small | medium | large-v3 (bigger = better, slower)
    LOCAL_WHISPER_DEVICE: str = "cpu"  # cpu | cuda
    LOCAL_WHISPER_COMPUTE: str = "int8"  # int8 on CPU, float16 on an NVIDIA GPU
    OPENAI_TRANSCRIBE_MODEL: str = "whisper-1"
    # "" = detect the language (French, Arabic, Tunisian dialect...); or force "fr" / "ar"
    TRANSCRIPTION_LANGUAGE: str = ""
    # Vocabulary hint for speech-to-text (brands, parts, words the garage uses)
    TRANSCRIPTION_PROMPT: str = (
        "Appel à un garage de batteries hybrides et électriques en Tunisie. Conversation en français, en arabe "
        "ou en derja tunisienne. Mots fréquents : batterie hybride, modules, équilibrage, diagnostic, devis, "
        "rendez-vous, voyant, code défaut P0A80, Toyota Prius, Auris, Yaris, RAV4, Lexus, Kia Niro, Hyundai Ioniq."
    )

    # Option A – the garage's own phone system (FreePBX / Asterisk) sends each recorded call here
    PBX_TOKEN: str = ""  # shared secret, same value in /etc/voltcare/pbx.conf on the PBX
    # shared secret for the offline invoicing program (facturation/): lets it sync clients and invoices
    # without an interactive login. Empty = disabled. Same value in the program (Paramètres).
    FACTURATION_SYNC_KEY: str = ""
    PBX_COUNTRY_CODE: str = "216"  # used to write local caller numbers as +216XXXXXXXX
    PBX_AGENT_NAMES: str = ""
    PBX_DID_SITES: str = ""  # "71000000=ampere": which website a dialled garage number belongs to  # "101=Sami,102=Amel": extension -> employee name in reports
    RECORDINGS_DIR: str = "recordings"

    # Option C - the garage's own mobile phone records its calls (Samsung/Xiaomi call recorder)
    # and a sync app (FolderSync over SFTP/FTP) copies each file into this folder. A sub-folder
    # named after a site slug = that site; files at the top = PHONE_SITE.
    PHONE_INBOX_DIR: str = ""        # empty = disabled
    PHONE_SITE: str = ""             # empty = first site of SITES
    PHONE_NUMBER: str = ""           # the garage mobile number, e.g. +21623025958 (shown as "called number")
    PHONE_AGENT_NAME: str = "Téléphone du garage"
    PHONE_TIMEZONE: str = "Africa/Tunis"  # time written in the recording file names
    PHONE_MIN_SECONDS: int = 5       # shorter recordings (hang-up, wrong number) are ignored

    # Website AI assistant (chat)
    AGENT_LANGUAGE: str = "fr"
    AGENT_VOICE: str = "Polly.Lea-Neural"
    HUMAN_TRANSFER_NUMBER: str = ""
    AGENT_MAX_TURNS: int = 12

    # Knowledge retrieval for the assistant (RAG, app/services/rag.py): local models, free, no quota
    RAG_ENABLED: bool = False  # True needs `pip install fastembed` and internet to download the models
    RAG_EMBED_MODEL: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    RAG_RERANK_MODEL: str = "jinaai/jina-reranker-v2-base-multilingual"  # empty = no reranking (hybrid order)
    RAG_MODELS_DIR: str = "models-cache"
    RAG_TOP_K: int = 5            # facts given to the AI per message
    RAG_CANDIDATES: int = 10      # candidates sent to the reranker (more = slower on CPU)
    RAG_RERANK_CHARS: int = 500   # start of each card read by the reranker (cards begin with the key facts)
    RAG_MIN_SCORE: float = 0.05   # reranker relevance (0..1) below which a fact is never used
    RAG_RELATIVE_SCORE: float = 0.5  # ...and facts scoring under half of the best one are dropped
    RAG_CHUNK_CHARS: int = 700    # guides are split into sections of at most this size

    # Twilio
    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: str = ""
    TWILIO_PHONE_NUMBER: str = ""
    TWILIO_VALIDATE_SIGNATURE: bool = True
    RECORD_CALLS: bool = True

    # Email
    MANAGER_EMAIL: str = "farwamotez@gmail.com"
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "VoltCare AI <no-reply@voltcare.fr>"
    SMTP_USE_TLS: bool = True

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def sites(self) -> dict[str, str]:
        pairs = (p.split("=", 1) for p in self.SITES.split(",") if "=" in p)
        out = {k.strip(): v.strip() for k, v in pairs}
        return out or {"voltcare": self.APP_NAME}

    @property
    def default_site(self) -> str:
        return next(iter(self.sites))

    @property
    def pbx_did_sites(self) -> dict[str, str]:
        pairs = (p.split("=", 1) for p in self.PBX_DID_SITES.split(",") if "=" in p)
        return {"".join(c for c in k if c.isdigit())[-8:]: v.strip() for k, v in pairs}

    @property
    def pbx_agents(self) -> dict[str, str]:
        pairs = (p.split("=", 1) for p in self.PBX_AGENT_NAMES.split(",") if "=" in p)
        return {k.strip(): v.strip() for k, v in pairs}

    @property
    def employee_numbers(self) -> list[str]:
        return [n.strip() for n in self.EMPLOYEE_NUMBERS.split(",") if n.strip()]

    @property
    def twilio_language(self) -> str:
        return "fr-FR" if self.AGENT_LANGUAGE == "fr" else "en-US"


@lru_cache
def get_settings() -> Settings:
    return Settings()
