"""Тесты liveness и readiness проб сервиса (пункт 7.3)."""
from __future__ import annotations

import autocheck.api.app as app_module


def test_liveness_and_readiness_with_available_db(client):
    live = client.get("/health/live")
    ready = client.get("/health/ready")

    assert live.status_code == 200
    assert live.json() == {"status": "alive"}
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "db": "ok"}


def test_readiness_fails_and_recovers_without_app_restart(client, monkeypatch):
    """7.3: при падении БД readiness -> 503, liveness -> 200; при возврате БД readiness -> 200."""
    db_up = {"ok": True}
    monkeypatch.setattr(app_module, "check_db_connection", lambda: db_up["ok"])

    # 1. БД доступна
    assert client.get("/health/ready").status_code == 200

    # 2. БД остановлена — readiness сообщает о неготовности, liveness остаётся 200
    db_up["ok"] = False
    ready_down = client.get("/health/ready")
    live_down = client.get("/health/live")
    assert ready_down.status_code == 503
    assert ready_down.json() == {"status": "not_ready", "db": "unavailable"}
    assert live_down.status_code == 200
    assert live_down.json() == {"status": "alive"}

    # 3. БД поднята снова — readiness восстанавливается без перезапуска приложения
    db_up["ok"] = True
    ready_recovered = client.get("/health/ready")
    assert ready_recovered.status_code == 200
    assert ready_recovered.json() == {"status": "ready", "db": "ok"}
