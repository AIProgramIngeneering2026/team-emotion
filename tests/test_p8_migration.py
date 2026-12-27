"""Тест миграции 0001_initial -> 0002_advisories и обратной совместимости (пункт 8.4)."""
from __future__ import annotations

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

import autocheck.storage.db as db
from autocheck.api.app import app
from tests.conftest import good_request


def test_migration_from_v1_preserves_job_and_persists_advisory_across_restart(tmp_path, monkeypatch):
    """8.4: Job из 0001_initial переживает миграцию 0002_advisories, сохранение решения и перезапуск."""
    db_url = f"sqlite:///{tmp_path / 'p8_compat.db'}"
    monkeypatch.setenv("AUTOCHECK_DB_URL", db_url)
    db._engine = None

    cfg = Config("alembic.ini")
    # 1. Поднимаем БД только до предыдущей ревизии 0001_initial
    command.upgrade(cfg, "0001_initial")

    client_v1 = TestClient(app, raise_server_exceptions=False)
    created = client_v1.post("/checks", json=good_request())
    assert created.status_code == 201
    job_id = created.json()["id"]

    # Чтение старым клиентом до обновления
    old_read_before = client_v1.get(f"/checks/{job_id}")
    assert old_read_before.status_code == 200
    before_payload = old_read_before.json()
    assert before_payload["status"] == "passed"

    # 2. Применяем новую миграцию 0002_advisories
    db._engine = None
    command.upgrade(cfg, "head")
    db._engine = None

    client_v2 = TestClient(app, raise_server_exceptions=False)
    # Старый клиент по-прежнему читает прежний результат; обычное чтение анализ не запускает
    assert client_v2.get(f"/checks/{job_id}").json() == before_payload
    assert client_v2.get(f"/checks/{job_id}/advisory").status_code == 404

    # Нельзя принять решение до появления предложения
    early_decision = client_v2.post(
        f"/checks/{job_id}/advisory/decision",
        json={"advisory_id": "nonexistent", "decision": "accept", "comment": "Рано"},
    )
    assert early_decision.status_code == 404
    assert early_decision.json()["error"]["code"] == "advisory_not_found"

    # 3. Запрашиваем предложение агента
    adv_resp = client_v2.post(f"/checks/{job_id}/advisory")
    assert adv_resp.status_code == 201
    adv_data = adv_resp.json()
    advisory_id = adv_data["advisory"]["id"]
    assert adv_data["advisory"]["status"] == "pending_decision"
    assert adv_data["advisory"]["action"] == "approve_and_merge"
    assert adv_data["decision"] is None

    # 4. Записываем решение оператора с обязательным комментарием
    dec_resp = client_v2.post(
        f"/checks/{job_id}/advisory/decision",
        json={
            "advisory_id": advisory_id,
            "decision": "accept",
            "comment": "Проверил результаты, можно вливать",
        },
    )
    assert dec_resp.status_code == 201
    dec_data = dec_resp.json()
    assert dec_data["advisory"]["status"] == "decided"
    assert dec_data["decision"]["decision"] == "accept"
    assert dec_data["decision"]["comment"] == "Проверил результаты, можно вливать"
    decided_at = dec_data["decision"]["decided_at"]
    assert decided_at

    # 5. Имитация перезапуска приложения (сброс движка и новый TestClient)
    if db._engine is not None:
        db._engine.dispose()
    db._engine = None
    client_restarted = TestClient(app, raise_server_exceptions=False)

    after_adv = client_restarted.get(f"/checks/{job_id}/advisory")
    assert after_adv.status_code == 200
    assert after_adv.json()["advisory"]["id"] == advisory_id
    assert after_adv.json()["advisory"]["status"] == "decided"
    assert after_adv.json()["decision"]["decision"] == "accept"
    assert after_adv.json()["decision"]["comment"] == "Проверил результаты, можно вливать"
    assert after_adv.json()["decision"]["decided_at"] == decided_at

    # Сравнение результата старого клиента до обновления и после перезапуска — байт-в-байт одинаково
    old_read_after = client_restarted.get(f"/checks/{job_id}")
    assert old_read_after.status_code == 200
    assert old_read_after.json() == before_payload

    # Проверка отката миграции (downgrade)
    if db._engine is not None:
        db._engine.dispose()
    db._engine = None
    command.downgrade(cfg, "0001_initial")
    db._engine = None
