"""POST /ask: run the agent and stream its steps as Server-Sent Events."""

from __future__ import annotations

import json
import logging
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.auth.ratelimit import rate_limited_user
from app.db.models import Conversation, Message, User
from app.db.session import session_factory
from app.schema.registry import get_registry
from app.services import get_agent, history_for, save_run

router = APIRouter(tags=["ask"])
log = logging.getLogger(__name__)


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    database_id: str
    conversation_id: str | None = None
    evidence: str = Field(default="", max_length=2000)
    today: date | None = None  # override "today" for reproducible demos


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _assistant_text(state) -> str:
    if state.status == "ok":
        parts = [state.summary or f"{state.result['row_count']} rows."]
        if state.final_sql:
            parts.append(f"SQL used: {state.final_sql}")
        return "\n".join(parts)
    return f"Couldn't answer: {state.failure}"


@router.post("/ask")
def ask(body: AskIn, user: User = Depends(rate_limited_user)):
    if body.database_id not in get_registry().configs:
        raise HTTPException(404, "unknown database")
    Session = session_factory()
    with Session() as db:
        if body.conversation_id:
            conv = db.get(Conversation, body.conversation_id)
            if conv is None or conv.user_id != user.id:
                raise HTTPException(404, "conversation not found")
            if conv.database_id != body.database_id:
                raise HTTPException(400, "conversation belongs to another database")
            history = history_for(db, conv.id)
        else:
            conv = Conversation(user_id=user.id, database_id=body.database_id, title=body.question[:80])
            db.add(conv)
            db.flush()
            history = []
        msg = Message(conversation_id=conv.id, role="user", content=body.question)
        db.add(msg)
        db.commit()
        conv_id, msg_id = conv.id, msg.id

    agent = get_agent()

    def stream():
        yield sse("start", {"conversation_id": conv_id})
        state = None
        sent = 0
        try:
            for state in agent.run_iter(body.question, body.database_id, history, body.today, body.evidence):
                while sent < len(state.events):
                    ev = state.events[sent]
                    sent += 1
                    yield sse(ev["event"], ev["data"])
        except Exception as e:  # noqa: BLE001 - never leave the client hanging
            log.exception("agent crashed")
            yield sse("error", {"message": f"internal error: {e.__class__.__name__}"})
            return
        with Session() as db:
            msg2 = Message(conversation_id=conv_id, role="assistant", content=_assistant_text(state),
                           run_id=state.run_id)
            db.add(msg2)
            db.flush()
            save_run(db, state, user.id, msg_id)
        yield sse("done", {"run_id": state.run_id, "conversation_id": conv_id, "status": state.status,
                           "latency_ms": round(state.elapsed_s * 1000), "cost_usd": round(state.cost_usd, 6),
                           "tokens": state.tokens, "repairs": state.repairs})

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
