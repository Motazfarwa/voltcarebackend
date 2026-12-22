"""Web channel of the AI agent: the "Talk to our assistant" widget on the website.

Same agent, same storage, same report-to-manager as phone calls, so you can
test the whole pipeline in the browser before buying a Twilio number.
The random `call_sid` acts as the visitor's private session token.
"""
import secrets

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import schemas
from app.database import get_db
from app.models import CallSession
from app.routers.voice import _finish
from app.services import call_agent
from app.services.call_analyzer import process_finished_call
from app.sites import current_site

router = APIRouter(prefix="/api/calls/web", tags=["AI assistant (web)"])


def _open_call(db: Session, sid: str) -> CallSession:
    call = db.scalar(select(CallSession).where(CallSession.call_sid == sid, CallSession.channel == "web"))
    if not call:
        raise HTTPException(404, "Session introuvable")
    return call


@router.post("/start", response_model=schemas.WebCallReply)
def start(payload: schemas.WebCallStartIn | None = None, db: Session = Depends(get_db), site: str = Depends(current_site)):
    call = CallSession(call_sid=f"WEB-{secrets.token_urlsafe(12)}", channel="web", from_number="web", site=site)
    db.add(call)
    db.commit()
    db.refresh(call)
    greeting = call_agent.greeting(call.site)
    call_agent.save_message(db, call, "agent", greeting)
    return schemas.WebCallReply(call_id=call.id, call_sid=call.call_sid, reply=greeting)


@router.post("/{sid}/message", response_model=schemas.WebCallReply)
def message(sid: str, payload: schemas.WebCallMessageIn, background: BackgroundTasks, db: Session = Depends(get_db)):
    call = _open_call(db, sid)
    if call.ended_at:
        raise HTTPException(409, "Cette conversation est terminée")
    turn = call_agent.next_turn(db, call, payload.message)
    ended = turn.action in ("end", "transfer")
    if ended:
        _finish(db, call, "completed")
        background.add_task(process_finished_call, call.id)
    return schemas.WebCallReply(call_id=call.id, call_sid=call.call_sid, reply=turn.reply, ended=ended)


@router.post("/{sid}/end", status_code=204)
def end(sid: str, background: BackgroundTasks, db: Session = Depends(get_db)):
    call = _open_call(db, sid)
    if not call.ended_at:
        _finish(db, call, "completed")
        background.add_task(process_finished_call, call.id)
