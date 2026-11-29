"""Общие фикстуры API/хранилища практики 4: временная БД с накатанными миграциями."""
from __future__ import annotations

import os

import pytest


@pytest.fixture()
def db_url(tmp_path) -> str:
    return f"sqlite:///{tmp_path/'test.db'}"


@pytest.fixture()
def migrated_db(db_url, monkeypatch):
    """Чистая БД, схема создана миграциями Alembic (не create_all)."""
    monkeypatch.setenv("AUTOCHECK_DB_URL", db_url)
    # сбросить закешированный движок хранилища
    import autocheck.storage.db as db

    db._engine = None

    from alembic import command
    from alembic.config import Config

    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")
    yield db_url
    db._engine = None


@pytest.fixture()
def client(migrated_db):
    from fastapi.testclient import TestClient

    from autocheck.api.app import app

    return TestClient(app, raise_server_exceptions=False)


SAMPLE_TEMPLATE = "# Шаблон\n\n## Цель\nтекст\n\n## Итог\nтекст\n"


def good_request() -> dict:
    """Запрос, по которому structure и sections проходят."""
    return {
        "repo": "AIProgramIngeneering2026/Zadania",
        "pr_number": 268,
        "checks": ["structure", "sections"],
        "params": {
            "structure": {"root": "teams/emotion/"},
            "sections": {"template": "templates/p1.md"},
        },
        "head_sha": "abc123",
        "files": {"teams/emotion/p1.md": "# Работа\n\n## Цель\nесть\n\n## Итог\nесть\n"},
        "base": {"templates/p1.md": SAMPLE_TEMPLATE},
    }
