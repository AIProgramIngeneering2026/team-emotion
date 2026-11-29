"""Интеграционные тесты API: обычный путь, формат ошибок, идемпотентность."""
from __future__ import annotations

from tests.conftest import good_request


def test_create_get_result_happy_path(client):
    # создать Job
    r = client.post("/checks", json=good_request())
    assert r.status_code == 201, r.text
    check_id = r.json()["id"]
    assert r.json()["status"] == "passed"

    # узнать состояние
    r2 = client.get(f"/checks/{check_id}")
    assert r2.status_code == 200
    assert r2.json()["status"] == "passed"

    # узнать результат
    r3 = client.get(f"/checks/{check_id}/result")
    assert r3.status_code == 200
    assert r3.json()["results"]["structure"]["status"] == "passed"


def test_failed_check_returns_problems(client):
    body = good_request()
    body["files"] = {"teams/other/p1.md": "# нет разделов\n"}  # файл вне root и без разделов
    r = client.post("/checks", json=body)
    assert r.status_code == 201
    assert r.json()["status"] == "failed"
    assert r.json()["results"]["structure"]["status"] == "failed"


# --- три разных ошибки в едином формате и с правильным статусом ---

def test_error_unknown_check(client):
    body = good_request()
    body["checks"] = ["structure", "no_such_tool"]
    r = client.post("/checks", json=body)
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["code"] == "unknown_check"
    assert set(err) == {"code", "message", "details"}


def test_error_validation_bad_params(client):
    body = good_request()
    body["params"]["structure"] = {}  # нет обязательного root
    r = client.post("/checks", json=body)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "validation_error"


def test_error_not_found(client):
    r = client.get("/checks/does-not-exist")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_error_request_validation(client):
    r = client.post("/checks", json={"repo": "x"})  # нет обязательных полей
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "validation_error"


def test_error_body_has_no_trace_or_sql(client):
    r = client.get("/checks/does-not-exist")
    text = r.text.lower()
    assert "traceback" not in text and "select" not in text and "sqlite" not in text


# --- идемпотентность ---

def test_idempotent_same_key_same_body_no_second_job(client):
    body = good_request()
    headers = {"Idempotency-Key": "k-1"}
    r1 = client.post("/checks", json=body, headers=headers)
    assert r1.status_code == 201
    r2 = client.post("/checks", json=body, headers=headers)
    assert r2.status_code == 200  # повтор, не создан новый
    assert r1.json()["id"] == r2.json()["id"]


def test_idempotent_same_key_other_body_conflict(client):
    headers = {"Idempotency-Key": "k-2"}
    r1 = client.post("/checks", json=good_request(), headers=headers)
    assert r1.status_code == 201
    other = good_request()
    other["pr_number"] = 999
    r2 = client.post("/checks", json=other, headers=headers)
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "idempotency_conflict"


def test_cancel_finished_rejected(client):
    # синхронный прогон завершает Проверку, отмена финальной отклоняется (защита от «двух итогов»)
    r = client.post("/checks", json=good_request())
    check_id = r.json()["id"]
    r2 = client.post(f"/checks/{check_id}/cancel")
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "invalid_transition"
