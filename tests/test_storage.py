"""Тесты хранилища: переживание перезапуска, миграции на пустой базе, одна транзакция."""
from __future__ import annotations

import pytest
import sqlalchemy as sa

from autocheck.core.check import Check, Status
from autocheck.core.tool import Problem, ToolResult
from autocheck.storage.db import make_engine
from autocheck.storage.repository import SqlCheckRepository


def _repo(url):
    from sqlalchemy.orm import sessionmaker

    engine = make_engine(url)
    return SqlCheckRepository(sessionmaker(bind=engine, future=True)())


def test_migrations_create_tables_on_empty_db(migrated_db):
    engine = make_engine(migrated_db)
    insp = sa.inspect(engine)
    tables = set(insp.get_table_names())
    assert {"checks", "check_results", "idempotency_keys", "alembic_version"} <= tables


def test_job_survives_restart(migrated_db):
    # записали одной «сессией сервиса»
    repo1 = _repo(migrated_db)
    check = Check(repo="r", pr_number=1, checks=("structure",))
    repo1.add(check)
    check.start("sha")
    check.record("structure", ToolResult.failed(Problem("плохо", "a.md")))
    check.finish()
    repo1.save_run(check)

    # новое подключение — как после перезапуска сервиса
    repo2 = _repo(migrated_db)
    loaded = repo2.get(check.id)
    assert loaded is not None
    assert loaded.status is Status.FAILED
    assert loaded.results["structure"].problems[0].path == "a.md"


def test_save_run_is_atomic(migrated_db):
    repo = _repo(migrated_db)
    check = Check(repo="r", pr_number=2, checks=("structure",))
    repo.add(check)
    check.start("sha")
    check.record("structure", ToolResult.passed())
    check.finish()
    # подсунем результат, который не сериализуется -> save_run должен откатить ВСЁ
    bad = check.results["structure"]
    check.results["structure"] = ToolResult("passed", (Problem(object(), "x"),))  # message не JSON
    with pytest.raises(Exception):
        repo.save_run(check)
    # состояние в БД не должно стать passed без результатов: транзакция откатилась
    fresh = _repo(migrated_db).get(check.id)
    assert fresh.status is Status.QUEUED
    assert fresh.results == {}
    check.results["structure"] = bad  # для чистоты
