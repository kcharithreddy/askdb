"""FastAPI application."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import select

from app.auth.security import hash_password
from app.config import get_settings
from app.db.models import User
from app.db.session import init_db, session_factory
from app.observability import metrics, setup_tracing
from app.routes import admin, ask, auth, databases, runs
from app.services import sync_databases

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("askdb")


def bootstrap() -> None:
    s = get_settings()
    init_db()
    with session_factory()() as db:
        email = s.admin_email.strip().lower()
        if not db.scalar(select(User).where(User.email == email)):
            db.add(User(email=email, password_hash=hash_password(s.admin_password), role="admin"))
            db.commit()
            log.info("created admin user %s", email)
        sync_databases(db)
    if s.jwt_secret == "change-me-in-production":
        log.warning("ASKDB_JWT_SECRET is the default value; set a real secret outside local development")


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_tracing(get_settings().otel_endpoint)
    bootstrap()
    yield


app = FastAPI(
    title="AskDB", version="1.0.0", lifespan=lifespan,
    description="Ask questions about a database in plain English; get the answer, the SQL and a chart.",
    # FastAPI's native OTel log bridge does not match the current opentelemetry-api logs module;
    # HTTP spans still come from its tracing integration once setup_tracing() installs a provider.
    telemetry={"logs": False},
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",") if o.strip()],
    allow_methods=["*"], allow_headers=["*"],
)


@app.middleware("http")
async def count_requests(request: Request, call_next):
    response = await call_next(request)
    route = request.scope.get("route")
    metrics.http_requests.labels(path=getattr(route, "path", "other"), status=str(response.status_code)).inc()
    return response


for r in (auth.router, databases.router, ask.router, runs.router, admin.router):
    app.include_router(r)


@app.get("/healthz", tags=["ops"])
def healthz():
    return {"ok": True}


@app.get("/metrics", tags=["ops"])
def prometheus_metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
