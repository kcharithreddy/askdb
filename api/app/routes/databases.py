from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.auth.security import current_user, require_admin
from app.db.models import Database, User
from app.db.session import get_db
from app.schema.registry import get_registry
from app.services import mark_indexed

router = APIRouter(prefix="/databases", tags=["databases"])


@router.get("")
def list_databases(db: Session = Depends(get_db), _: User = Depends(current_user)):
    reg = get_registry()
    out = []
    for cfg in reg.configs.values():
        row = db.get(Database, cfg.id)
        out.append({
            "id": cfg.id, "name": cfg.name, "dialect": cfg.dialect,
            "schema_hash": row.schema_hash if row else None,
            "indexed_at": row.indexed_at.isoformat() if row and row.indexed_at else None,
        })
    return out


@router.post("/{db_id}/index")
async def reindex(db_id: str, force: bool = False, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    reg = get_registry()
    if db_id not in reg.configs:
        raise HTTPException(404, "unknown database")
    try:
        version, rebuilt = await run_in_threadpool(reg.reindex, db_id, force)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"indexing failed: {e}") from e
    mark_indexed(db, db_id, version)
    return {"id": db_id, "schema_hash": version, "rebuilt": rebuilt}


@router.get("/{db_id}/schema")
async def get_schema(db_id: str, _: User = Depends(current_user)):
    reg = get_registry()
    if db_id not in reg.configs:
        raise HTTPException(404, "unknown database")
    try:
        idx = await run_in_threadpool(reg.get, db_id)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"could not load database: {e}") from e
    s = idx.schema
    return {
        "id": db_id, "dialect": s.dialect, "version": idx.version,
        "tables": [
            {"name": t.name, "description": t.description, "row_count": t.row_count,
             "columns": [{"name": c.name, "type": c.type, "primary_key": c.primary_key,
                          "description": c.description} for c in t.columns]}
            for t in s.tables
        ],
        "foreign_keys": [{"from": f"{f.table}.{f.column}", "to": f"{f.ref_table}.{f.ref_column}",
                          "inferred": f.inferred} for f in s.foreign_keys],
        "glossary": idx.cfg.glossary,
    }
