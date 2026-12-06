"""E2E: один сквозной путь через API и закрытие форматов ошибок (пункты 5.3 / 5.6).

Прогон идёт через настоящий HTTP-слой (TestClient) и настоящее хранилище (SQLite в temp-файле
с накатанными миграциями). GitHub не вызывается: файлы PR передаются в теле запроса.
"""
import pytest

from tests.conftest import good_request


def test_full_path_create_state_result_passed(client):
    # Arrange
    body = good_request()

    # Act: создать Проверку
    created = client.post("/checks", json=body)
    # Assert: создана и сразу завершилась успехом
    assert created.status_code == 201, created.text
    check_id = created.json()["id"]
    assert created.json()["status"] == "passed"

    # Act: узнать состояние
    state = client.get(f"/checks/{check_id}")
    # Assert
    assert state.status_code == 200
    assert state.json()["status"] == "passed"

    # Act: узнать результат
    result = client.get(f"/checks/{check_id}/result")
    # Assert: по каждой проверке есть результат
    assert result.status_code == 200
    results = result.json()["results"]
    assert results["structure"]["status"] == "passed"
    assert results["sections"]["status"] == "passed"


def test_full_path_reports_problems_when_sections_empty(client):
    # Arrange: файл с пустым разделом шаблона
    body = good_request()
    body["files"] = {"teams/emotion/p1.md": "# Работа\n\n## Цель\n\n## Итог\nесть\n"}

    # Act
    r = client.post("/checks", json=body)

    # Assert: Проверка завершилась failed, проблема видна в результате
    assert r.status_code == 201
    assert r.json()["status"] == "failed"
    problems = r.json()["results"]["sections"]["problems"]
    assert any("Цель" in p["message"] for p in problems)


@pytest.mark.parametrize(
    "mutate, status, code",
    [
        (lambda b: b.update(checks=["structure", "nope"]), 400, "unknown_check"),
        (lambda b: b["params"].update(structure={}), 400, "validation_error"),
        (lambda b: b.update(pr_number=0), 400, "validation_error"),
    ],
    ids=["unknown_check", "bad_params", "bad_pr_number"],
)
def test_create_errors_use_single_format(client, mutate, status, code):
    # Arrange
    body = good_request()
    mutate(body)

    # Act
    r = client.post("/checks", json=body)

    # Assert: единый формат ошибки и правильный статус
    assert r.status_code == status
    err = r.json()["error"]
    assert err["code"] == code
    assert set(err) == {"code", "message", "details"}


def test_idempotent_replay_returns_same_job(client):
    # Arrange
    body = good_request()
    headers = {"Idempotency-Key": "e2e-1"}

    # Act: один и тот же запрос дважды
    first = client.post("/checks", json=body, headers=headers)
    second = client.post("/checks", json=body, headers=headers)

    # Assert: повтор не создаёт второй Job
    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
