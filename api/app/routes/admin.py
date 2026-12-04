from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.security import require_admin
from app.db.models import EvalRun, Feedback, Run, User
from app.db.session import get_db

router = APIRouter(prefix="/admin", tags=["admin"])


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    k = min(len(v) - 1, max(0, round(p / 100 * (len(v) - 1))))
    return round(v[k], 1)


@router.get("/metrics")
def admin_metrics(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    runs = db.execute(select(Run.status, Run.latency_ms, Run.cost_usd, Run.repairs, Run.tokens)).all()
    total = len(runs)
    by_status: dict[str, int] = {}
    for r in runs:
        by_status[r.status] = by_status.get(r.status, 0) + 1
    up = db.scalar(select(func.count()).select_from(Feedback).where(Feedback.rating > 0)) or 0
    down = db.scalar(select(func.count()).select_from(Feedback).where(Feedback.rating < 0)) or 0
    lat = [r.latency_ms for r in runs]
    evals = db.scalars(select(EvalRun).order_by(EvalRun.created_at.desc()).limit(10)).all()
    return {
        "runs": total,
        "by_status": by_status,
        "answer_rate": round(by_status.get("ok", 0) / total, 3) if total else None,
        "repair_rate": round(sum(1 for r in runs if r.repairs > 0) / total, 3) if total else None,
        "feedback": {"up": up, "down": down,
                     "accuracy_from_feedback": round(up / (up + down), 3) if up + down else None},
        "latency_ms": {"p50": _pct(lat, 50), "p95": _pct(lat, 95)},
        "cost_usd": {"total": round(sum(r.cost_usd for r in runs), 4),
                     "per_question": round(sum(r.cost_usd for r in runs) / total, 6) if total else None},
        "tokens_per_question": round(sum(r.tokens for r in runs) / total) if total else None,
        "eval_runs": [{"id": e.id, "benchmark": e.benchmark, "split": e.split, "config": e.config_json,
                       "metrics": e.metrics_json, "created_at": e.created_at.isoformat()} for e in evals],
    }
