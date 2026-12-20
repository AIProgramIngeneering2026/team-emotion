"""Тесты структурированного журнала Job, correlation ID и защиты секретов (пункты 7.1 и 7.2)."""
from __future__ import annotations

import json
import logging

import pytest

from autocheck.logging_utils import LOGGER_NAME, JsonEventFormatter, emit_event, sanitize_value
from tests.conftest import good_request
from tests.fake_github import FakeGitHubServer


def _parse_events(caplog) -> list[dict]:
    events = []
    for rec in caplog.records:
        if rec.name == LOGGER_NAME:
            events.append(json.loads(rec.getMessage()))
    return events


def test_job_events_logged_for_success(client, caplog):
    """7.1: журнал фиксирует начало и успешное завершение Job со всеми обязательными полями."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    resp = client.post("/checks", json=good_request())
    assert resp.status_code == 201
    job_id = resp.json()["id"]

    events = _parse_events(caplog)
    started = [e for e in events if e["event"] == "job_started" and e["job_id"] == job_id]
    finished = [e for e in events if e["event"] == "job_finished" and e["job_id"] == job_id]

    assert len(started) == 1
    assert started[0]["operation"] == "run_check"
    assert started[0]["level"] == "INFO"
    assert "time" in started[0]

    assert len(finished) == 1
    assert finished[0]["operation"] == "run_check"
    assert finished[0]["outcome"] == "passed"
    assert finished[0]["level"] == "INFO"
    assert "time" in finished[0]


def test_job_events_logged_for_expected_failure(client, monkeypatch, caplog):
    """7.1: предусмотренный отказ внешней зависимости фиксируется с outcome=error и error_code."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with FakeGitHubServer() as server:
        server.mode = "corrupted_files_payload"
        monkeypatch.setenv("AUTOCHECK_GITHUB_URL", server.base_url)

        resp = client.post(
            "/checks",
            json={
                "repo": "AIProgramIngeneering2026/Zadania",
                "pr_number": 71,
                "head_sha": "abc123",
                "checks": ["structure"],
                "params": {"structure": {"root": "teams/emotion/"}},
            },
        )

    assert resp.status_code == 201
    job_id = resp.json()["id"]
    events = _parse_events(caplog)
    finished = [e for e in events if e["event"] == "job_finished" and e["job_id"] == job_id]

    assert len(finished) == 1
    assert finished[0]["level"] == "ERROR"
    assert finished[0]["outcome"] == "error"
    assert finished[0]["error_code"] == "bad_github_response"
    assert finished[0]["operation"] == "run_check"


def test_correlation_id_links_creation_execution_and_status_query(client, caplog):
    """7.2: POST и GET имеют разные correlation_id, но связываются по job_id и creation_correlation_id."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)

    create_resp = client.post("/checks", json=good_request())
    assert create_resp.status_code == 201
    create_cid = create_resp.headers["X-Correlation-ID"]
    job_id = create_resp.json()["id"]

    status_resp = client.get(f"/checks/{job_id}")
    assert status_resp.status_code == 200
    status_cid = status_resp.headers["X-Correlation-ID"]

    assert create_cid != status_cid

    events = _parse_events(caplog)
    job_started = next(e for e in events if e["event"] == "job_started" and e["job_id"] == job_id)
    job_finished = next(e for e in events if e["event"] == "job_finished" and e["job_id"] == job_id)
    status_queried = next(e for e in events if e["event"] == "job_status_queried" and e["job_id"] == job_id)

    assert job_started["creation_correlation_id"] == create_cid
    assert job_finished["creation_correlation_id"] == create_cid
    assert status_queried["correlation_id"] == status_cid
    assert status_queried["job_id"] == job_id
    assert status_queried["correlation_id"] != create_cid


def test_secrets_and_user_documents_not_logged(client, caplog):
    """7.2: искусственный секрет и содержимое файлов пользователя не попадают в журнал."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    fake_secret = "ghp_SUPER_SECRET_TEST_TOKEN_987654321"
    user_doc_text = "CONFIDENTIAL_STUDENT_CONTENT_DO_NOT_LOG_42"

    body = good_request()
    body["files"] = {
        "teams/emotion/p1.md": f"# Работа\n\n## Цель\n{user_doc_text}\n\n## Итог\nесть\n"
    }

    resp = client.post(
        "/checks",
        json=body,
        headers={
            "Authorization": f"Bearer {fake_secret}",
            "X-Api-Key": fake_secret,
        },
    )
    assert resp.status_code == 201

    # Также проверяем санитайзер напрямую при попытке передать секрет в событие
    emit_event(
        "diagnostic_check",
        authorization=f"Bearer {fake_secret}",
        note=f"header had Bearer {fake_secret}",
        files={"doc.md": user_doc_text},
        nested={"token": fake_secret, "items": [f"token={fake_secret}"]},
    )

    raw_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert fake_secret not in raw_logs
    assert user_doc_text not in raw_logs


def test_json_formatter_handles_plain_log_record():
    formatter = JsonEventFormatter()
    rec = logging.LogRecord("test", logging.INFO, __file__, 1, "Bearer ghp_123456", (), None)
    formatted = json.loads(formatter.format(rec))
    assert "ghp_123456" not in formatted["message"]
    assert formatted["level"] == "INFO"
    assert sanitize_value("password", "qwerty") == "[REDACTED]"
