import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app import migrations
from app.database import Base, engine
from app.routers import admin, admin_crm, auth, calls, catalog, contact, diagnostics, pbx, shop, voice

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
settings = get_settings()

@asynccontextmanager
async def lifespan(_: FastAPI):
    # Creates missing tables. For schema changes in production, add Alembic migrations.
    Base.metadata.create_all(bind=engine)
    migrations.upgrade(engine)
    from app.services.phone_inbox import start_watcher

    stop = start_watcher()  # recordings synced from the garage mobile (PHONE_INBOX_DIR)
    from app.services.rag import warm_up

    warm_up()  # load the assistant's knowledge search in the background
    yield
    if stop:
        stop.set()


app = FastAPI(
    lifespan=lifespan,
    title=f"{settings.APP_NAME} API",
    description="Hybrid / EV battery diagnostic, repair & shop – with an AI phone agent.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health", tags=["health"])
def health():
    return {"status": "ok", "app": settings.APP_NAME, "llm": settings.LLM_PROVIDER}


@app.get("/api/sites", tags=["health"])
def sites():
    """The websites sharing this backend (slug -> name), used by the back-office filters."""
    return [{"slug": k, "name": v} for k, v in settings.sites.items()]


for r in (catalog.router, shop.router, diagnostics.router, contact.router, auth.router, calls.router, voice.router, pbx.router, admin.router, admin_crm.router):
    app.include_router(r)
