from __future__ import annotations

import os
import shutil
from datetime import date
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DEMO_DB = REPO / "data" / "demo" / "ecommerce.sqlite"
TODAY = date(2026, 12, 10)


@pytest.fixture(scope="session", autouse=True)
def isolated_env(tmp_path_factory):
    """Point every path/setting at a temp dir, before the app reads its settings."""
    if not DEMO_DB.exists():
        import subprocess
        import sys

        subprocess.run([sys.executable, str(REPO / "demo" / "generate_demo.py")], check=True)
    tmp = tmp_path_factory.mktemp("askdb")
    shutil.copy(DEMO_DB, tmp / "ecommerce.sqlite")
    dbs = tmp / "databases.yaml"
    dbs.write_text(
        (REPO / "databases.yaml").read_text().replace("data/demo/ecommerce.sqlite", str(tmp / "ecommerce.sqlite"))
    )
    env = {
        "ASKDB_APP_DATABASE_URL": f"sqlite:///{tmp / 'app.db'}",
        "ASKDB_DATABASES_FILE": str(dbs),
        "ASKDB_INDEX_DIR": str(tmp / "indexes"),
        "ASKDB_EMBEDDER": "tfidf",
        "ASKDB_LLM_PROVIDER": "fake",
        "ASKDB_LLM_MODEL": "fake-model",
        "ASKDB_LLM_CACHE": "off",
        "ASKDB_REDIS_URL": "",
        "ASKDB_RATE_LIMIT_PER_MINUTE": "1000",
        "ASKDB_JWT_SECRET": "test-secret",
    }
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    from app.config import get_settings

    get_settings.cache_clear()
    yield tmp
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def registry(isolated_env):
    from app.schema.registry import Registry, set_registry

    reg = Registry()
    reg.reindex("ecommerce")
    set_registry(reg)
    return reg


@pytest.fixture(scope="session")
def idx(registry):
    return registry.get("ecommerce")


class Script:
    """Fake LLM: replies chosen by a function of (system, user); records every call."""

    def __init__(self, fn):
        self.fn = fn
        self.calls: list[tuple[str, str]] = []

    def __call__(self, system, user):
        self.calls.append((system, user))
        return self.fn(system, user, len(self.calls))


def make_llm(fn):
    from app.llm.gateway import FakeProvider, LLMGateway

    script = Script(fn)
    return LLMGateway(FakeProvider(responder=script), "fake-model"), script


def is_summary(system: str) -> bool:
    return "explain a database query result" in system


def is_rewrite(system: str) -> bool:
    return "standalone question" in system
