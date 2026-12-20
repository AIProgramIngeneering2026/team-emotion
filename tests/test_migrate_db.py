"""Тесты переноса данных между БД и проверки подключения (пункт 7.4)."""
from __future__ import annotations

from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

import autocheck.storage.db as db
from autocheck.core.check import Check, Status
from autocheck.core.tool import Problem, ToolResult
from autocheck.storage.repository import SqlCheckRepository
from scripts.migrate_sqlite_to_pg import migrate_data


def _upgrade_db(url: str, monkeypatch) -> None:
    monkeypatch.setenv("AUTOCHECK_DB_URL", url)
    db._engine = None
    command.upgrade(Config("alembic.ini"), "head")
    db._engine = None


def test_migrate_data_transfers_check_results_and_idempotency(tmp_path, monkeypatch):
    """7.4: тестовая Job с результатами и ключом идемпотентности переносится в целевую БД."""
    src_url = f"sqlite:///{tmp_path / 'source.db'}"
    dst_url = f"sqlite:///{tmp_path / 'target.db'}"
    _upgrade_db(src_url, monkeypatch)
    _upgrade_db(dst_url, monkeypatch)

    # Создаём тестовую Job в исходной БД
    src_engine = db.make_engine(src_url)
    check = Check(repo="org/repo", pr_number=74, checks=("structure",), params={"structure": {"root": "teams/emotion/"}})
    check.start("sha-74")
    check.record("structure", ToolResult(status="passed", problems=(Problem("ok", "teams/emotion/p7.md"),)))
    check.finish()
    with Session(src_engine) as s:
        repo = SqlCheckRepository(s)
        repo.add(check)
        repo.save_run(check)
        repo.save_idempotent("idem-74", "hash-74", check.id)
    src_engine.dispose()

    # Переносим в целевую БД
    stats = migrate_data(src_url, dst_url)
    assert stats.checks == 1
    assert stats.results == 1
    assert stats.idempotency_keys == 1

    # Повторный запуск идемпотентен — дубликаты не создаются
    stats_again = migrate_data(src_url, dst_url)
    assert stats_again.checks == 0
    assert stats_again.idempotency_keys == 0

    # Проверяем доступность записи в целевой БД
    dst_engine = db.make_engine(dst_url)
    with Session(dst_engine) as s:
        loaded = SqlCheckRepository(s).get(check.id)
        assert loaded is not None
        assert loaded.status is Status.PASSED
        assert loaded.results["structure"].status == "passed"
        assert SqlCheckRepository(s).find_idempotent("idem-74").check_id == check.id
    dst_engine.dispose()


def test_check_db_connection_ok_and_error(migrated_db, monkeypatch):
    assert db.check_db_connection() is True

    def _broken_engine():
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(db, "get_engine", _broken_engine)
    assert db.check_db_connection() is False
