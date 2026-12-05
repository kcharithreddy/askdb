from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db.models import Base

_engine: Engine | None = None
_SessionLocal: sessionmaker | None = None


def get_engine() -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        url = get_settings().app_database_url
        if url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url.removeprefix("postgresql://")
        kwargs = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
            kwargs = {"connect_args": {"check_same_thread": False}}
        _engine = create_engine(url, **kwargs)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def reset_engine() -> None:
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine, _SessionLocal = None, None


ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"


def init_db() -> None:
    """Bring the app database up to the latest Alembic revision.

    A database created before migrations existed (tables present, no alembic_version)
    is stamped at head instead of migrated. Without alembic.ini (e.g. a stripped
    install) it falls back to create_all.
    """
    engine = get_engine()
    if not ALEMBIC_INI.exists():
        Base.metadata.create_all(engine)
        return
    logging.getLogger("alembic").setLevel(logging.WARNING)  # its plugins log at import time
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["configure_logging"] = False
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        tables = set(inspect(conn).get_table_names())
        if "alembic_version" not in tables and "runs" in tables:
            command.stamp(cfg, "head")
        else:
            command.upgrade(cfg, "head")


def session_factory() -> sessionmaker:
    get_engine()
    return _SessionLocal


def get_db() -> Iterator[Session]:
    db = session_factory()()
    try:
        yield db
    finally:
        db.close()
