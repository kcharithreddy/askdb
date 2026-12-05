"""Command line: index databases, load few-shot examples, create users.

    python -m app.cli index [--db ID] [--force]
    python -m app.cli load-examples FILE.json      # [{"db_id", "question", "sql"}]
    python -m app.cli create-user EMAIL PASSWORD [--admin]
    python -m app.cli set-password EMAIL [PASSWORD]      # PASSWORD defaults to ASKDB_ADMIN_PASSWORD
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import select


def cmd_index(args) -> int:
    from app.db.session import init_db, session_factory
    from app.schema.registry import get_registry
    from app.services import mark_indexed, sync_databases

    init_db()
    reg = get_registry()
    ids = [args.db] if args.db else list(reg.configs)
    rc = 0
    with session_factory()() as db:
        sync_databases(db)
        for db_id in ids:
            try:
                version, rebuilt = reg.reindex(db_id, force=args.force)
                mark_indexed(db, db_id, version)
                print(f"{db_id}: {'indexed' if rebuilt else 'up to date'} (schema {version})")
            except Exception as e:  # noqa: BLE001
                print(f"{db_id}: FAILED - {e}", file=sys.stderr)
                rc = 1
    return rc


def cmd_load_examples(args) -> int:
    from app.db.models import Example
    from app.db.session import init_db, session_factory

    init_db()
    items = json.loads(Path(args.file).read_text())
    added = 0
    with session_factory()() as db:
        for it in items:
            exists = db.scalar(select(Example).where(Example.database_id == it["db_id"],
                                                     Example.question == it["question"]))
            if exists:
                continue
            db.add(Example(database_id=it["db_id"], question=it["question"], sql=it["sql"], verified=True))
            added += 1
        db.commit()
    print(f"added {added} examples ({len(items) - added} already present)")
    return 0


def cmd_create_user(args) -> int:
    from app.auth.security import hash_password
    from app.db.models import User
    from app.db.session import init_db, session_factory

    init_db()
    with session_factory()() as db:
        db.add(User(email=args.email.lower(), password_hash=hash_password(args.password),
                    role="admin" if args.admin else "user"))
        db.commit()
    print("ok")
    return 0


def cmd_set_password(args) -> int:
    from app.auth.security import hash_password
    from app.config import get_settings
    from app.db.models import User
    from app.db.session import init_db, session_factory

    password = args.password or get_settings().admin_password
    if not password:
        print("no password given and ASKDB_ADMIN_PASSWORD is empty", file=sys.stderr)
        return 1
    init_db()
    with session_factory()() as db:
        user = db.scalar(select(User).where(User.email == args.email.strip().lower()))
        if user is None:
            print(f"no user {args.email}", file=sys.stderr)
            return 1
        user.password_hash = hash_password(password)
        db.commit()
    print(f"password updated for {user.email}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="askdb")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("index", help="introspect and index target databases")
    s.add_argument("--db")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_index)
    s = sub.add_parser("load-examples", help="load verified few-shot examples")
    s.add_argument("file")
    s.set_defaults(func=cmd_load_examples)
    s = sub.add_parser("create-user")
    s.add_argument("email")
    s.add_argument("password")
    s.add_argument("--admin", action="store_true")
    s.set_defaults(func=cmd_create_user)
    s = sub.add_parser("set-password", help="reset a user's password (default: ASKDB_ADMIN_PASSWORD)")
    s.add_argument("email")
    s.add_argument("password", nargs="?")
    s.set_defaults(func=cmd_set_password)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
