from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.security import current_user, require_admin
from app.db.models import Conversation, Example, Feedback, Run, User
from app.db.session import get_db
from app.observability import metrics
from app.services import examples

router = APIRouter(tags=["runs"])


def _get_run(db: Session, run_id: str, user: User) -> Run:
    run = db.get(Run, run_id)
    if run is None or (run.user_id != user.id and user.role != "admin"):
        raise HTTPException(404, "run not found")
    return run


@router.get("/runs/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    run = _get_run(db, run_id, user)
    fb = db.scalars(select(Feedback).where(Feedback.run_id == run_id)).all()
    return {
        "id": run.id, "question": run.question, "standalone_question": run.standalone_question,
        "database_id": run.database_id, "status": run.status, "failure": run.failure, "final_sql": run.final_sql,
        "attempts": run.attempts, "repairs": run.repairs, "tokens": run.tokens, "cost_usd": run.cost_usd,
        "latency_ms": run.latency_ms, "model": run.model, "summary": run.summary, "result": run.result_preview,
        "created_at": run.created_at.isoformat(), "record": run.record,
        "steps": [{"step": s.step, "input": s.input_json, "output": s.output_json, "duration_ms": s.duration_ms}
                  for s in run.steps],
        "feedback": [{"rating": f.rating, "note": f.note} for f in fb],
    }


class FeedbackIn(BaseModel):
    rating: int = Field(description="+1 or -1")
    note: str = Field(default="", max_length=2000)


@router.post("/runs/{run_id}/feedback", status_code=201)
def feedback(run_id: str, body: FeedbackIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if body.rating not in (1, -1):
        raise HTTPException(400, "rating must be 1 or -1")
    _get_run(db, run_id, user)
    existing = db.scalar(select(Feedback).where(Feedback.run_id == run_id, Feedback.user_id == user.id))
    if existing:
        existing.rating, existing.note = body.rating, body.note
    else:
        db.add(Feedback(run_id=run_id, user_id=user.id, rating=body.rating, note=body.note))
    db.commit()
    metrics.feedback_total.labels(rating="up" if body.rating > 0 else "down").inc()
    return {"ok": True}


@router.post("/runs/{run_id}/promote", status_code=201)
def promote(run_id: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Admin review: turn a good answer into a verified few-shot example."""
    run = _get_run(db, run_id, user)
    if run.status != "ok" or not run.final_sql:
        raise HTTPException(400, "only successful runs can be promoted")
    ex = Example(database_id=run.database_id, question=run.standalone_question or run.question, sql=run.final_sql,
                 verified=True, source_run_id=run.id)
    db.add(ex)
    db.commit()
    examples.invalidate()
    return {"id": ex.id}


@router.get("/conversations")
def list_conversations(db: Session = Depends(get_db), user: User = Depends(current_user)):
    convs = db.scalars(select(Conversation).where(Conversation.user_id == user.id)
                       .order_by(Conversation.created_at.desc()).limit(50)).all()
    return [{"id": c.id, "title": c.title, "database_id": c.database_id, "created_at": c.created_at.isoformat()}
            for c in convs]


@router.get("/conversations/{conv_id}")
def get_conversation(conv_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    c = db.get(Conversation, conv_id)
    if c is None or c.user_id != user.id:
        raise HTTPException(404, "conversation not found")
    runs = {r.id: r for r in db.scalars(select(Run).where(Run.id.in_([m.run_id for m in c.messages if m.run_id])))}
    out = []
    for m in c.messages:
        item = {"id": m.id, "role": m.role, "content": m.content, "run_id": m.run_id,
                "created_at": m.created_at.isoformat()}
        r = runs.get(m.run_id) if m.run_id else None
        if r:
            item["run"] = {"status": r.status, "final_sql": r.final_sql, "result": r.result_preview,
                           "summary": r.summary, "failure": r.failure, "chart": (r.record or {}).get("chart"),
                           "warnings": (r.record or {}).get("warnings", [])}
        out.append(item)
    return {"id": c.id, "title": c.title, "database_id": c.database_id, "messages": out}
