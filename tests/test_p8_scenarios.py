"""Автотесты повторов, конкуренции, отказов и сохранности Job (пункт 8.5).

Каждый независимый сценарий использует отдельное задание (Job).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import autocheck.api.deps as deps
import autocheck.storage.db as db
from autocheck.adapters.mock_advisor import MockAdvisorTool
from autocheck.api.app import app
from autocheck.core.check import Check, Status
from autocheck.storage.repository import SqlCheckRepository
from tests.conftest import good_request
from tests.fake_github import FakeGitHubServer


def _create_passed_job(client) -> str:
    resp = client.post("/checks", json=good_request())
    assert resp.status_code == 201
    assert resp.json()["status"] == "passed"
    return resp.json()["id"]


def _create_failed_job(client) -> str:
    body = good_request()
    body["files"] = {"teams/emotion/p1.md": "# Работа\n\n## Цель\n\n## Итог\nесть\n"}
    resp = client.post("/checks", json=body)
    assert resp.status_code == 201
    assert resp.json()["status"] == "failed"
    return resp.json()["id"]


def test_success_and_failure_jobs_accept_and_reject(client):
    """8.5.1: для успешного и неуспешного Job доступно предложение; принятие на одном, отклонение на другом."""
    passed_id = _create_passed_job(client)
    failed_id = _create_failed_job(client)

    adv_ok = client.post(f"/checks/{passed_id}/advisory")
    assert adv_ok.status_code == 201
    assert adv_ok.json()["advisory"]["action"] == "approve_and_merge"
    assert adv_ok.json()["advisory"]["status"] == "pending_decision"

    dec_accept = client.post(
        f"/checks/{passed_id}/advisory/decision",
        json={
            "advisory_id": adv_ok.json()["advisory"]["id"],
            "decision": "accept",
            "comment": "Подтверждаю, формальные проверки пройдены",
        },
    )
    assert dec_accept.status_code == 201
    assert dec_accept.json()["decision"]["decision"] == "accept"

    adv_fail = client.post(f"/checks/{failed_id}/advisory")
    assert adv_fail.status_code == 201
    assert adv_fail.json()["advisory"]["action"] == "request_student_fixes"

    dec_reject = client.post(
        f"/checks/{failed_id}/advisory/decision",
        json={
            "advisory_id": adv_fail.json()["advisory"]["id"],
            "decision": "reject",
            "comment": "Отклоняю совет: обсудим раздел на защите вручную",
        },
    )
    assert dec_reject.status_code == 201
    assert dec_reject.json()["decision"]["decision"] == "reject"


def test_running_job_and_unknown_id_fail_before_advisor_call(client, monkeypatch):
    """8.5.2: выполняющийся Job и неизвестный ID отклоняются ДО вызова агента."""
    spy_advisor = MockAdvisorTool()
    monkeypatch.setattr(deps, "get_advisor_tool", lambda: spy_advisor)

    # Неизвестный ID
    missing = client.post("/checks/00000000-0000-0000-0000-000000000000/advisory")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"

    # Job в состоянии running (не завершена)
    running = Check(repo="org/repo", pr_number=85, checks=("structure",))
    running.start("sha-running")
    with Session(db.get_engine()) as session:
        SqlCheckRepository(session).add(running)

    in_progress = client.post(f"/checks/{running.id}/advisory")
    assert in_progress.status_code == 409
    assert in_progress.json()["error"]["code"] == "job_not_finished"
    assert spy_advisor.call_count == 0


def test_concurrent_advisory_requests_return_single_proposal(client):
    """8.5.3: два одновременных запроса анализа одной попытки возвращают один ID и одинаковое содержание."""
    job_id = _create_passed_job(client)
    barrier = threading.Barrier(2)

    def _call():
        local_client = TestClient(app, raise_server_exceptions=False)
        barrier.wait()
        return local_client.post(f"/checks/{job_id}/advisory")

    with ThreadPoolExecutor(max_workers=2) as pool:
        r1, r2 = [f.result() for f in [pool.submit(_call), pool.submit(_call)]]

    assert {r1.status_code, r2.status_code} <= {200, 201}
    assert 201 in {r1.status_code, r2.status_code}
    assert r1.json()["advisory"] == r2.json()["advisory"]


def test_lost_decision_response_replay_returns_same_decision_and_time(client):
    """8.5.4: при потере ответа повтор того же запроса решения возвращает прежний выбор, комментарий и время."""
    job_id = _create_passed_job(client)
    adv_id = client.post(f"/checks/{job_id}/advisory").json()["advisory"]["id"]
    payload = {
        "advisory_id": adv_id,
        "decision": "accept",
        "comment": "Сверю с журналом провайдера",
    }

    # Первая отправка (клиент «не получил» ответ, хотя сервер сохранил решение)
    first = client.post(f"/checks/{job_id}/advisory/decision", json=payload)
    assert first.status_code == 201
    original_time = first.json()["decision"]["decided_at"]

    # Повтор того же запроса после потери ответа
    replay = client.post(f"/checks/{job_id}/advisory/decision", json=payload)
    assert replay.status_code == 200
    assert replay.json()["decision"]["decision"] == "accept"
    assert replay.json()["decision"]["comment"] == "Сверю с журналом провайдера"
    assert replay.json()["decision"]["decided_at"] == original_time


def test_concurrent_opposing_decisions_keep_one_winner_and_conflict_other(client):
    """8.5.5: два оператора одновременно принимают противоположные решения — одно побеждает, второе 409."""
    job_id = _create_failed_job(client)
    adv_id = client.post(f"/checks/{job_id}/advisory").json()["advisory"]["id"]
    barrier = threading.Barrier(2)

    def _decide(decision: str, comment: str):
        local_client = TestClient(app, raise_server_exceptions=False)
        barrier.wait()
        return local_client.post(
            f"/checks/{job_id}/advisory/decision",
            json={"advisory_id": adv_id, "decision": decision, "comment": comment},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_decide, "accept", "Оператор 1: принять")
        f2 = pool.submit(_decide, "reject", "Оператор 2: отклонить")
        r1, r2 = f1.result(), f2.result()

    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [201, 409]
    winner = r1 if r1.status_code == 201 else r2
    loser = r2 if r1.status_code == 201 else r1
    assert loser.json()["error"]["code"] == "decision_conflict"

    # При чтении виден победивший вариант
    stored = client.get(f"/checks/{job_id}/advisory")
    assert stored.status_code == 200
    assert stored.json()["decision"] == winner.json()["decision"]


def test_advisor_failures_save_nothing_and_allow_retry_after_recovery(client, monkeypatch):
    """8.5.6: таймаут, запрещённое действие, выдуманный факт, confidence > 1 -> отказ, потом восстановление."""
    job_id = _create_passed_job(client)

    failure_cases = [
        ("timeout", 504, "advisor_timeout"),
        ("forbidden_action", 502, "invalid_advisor_response"),
        ("fabricated_evidence", 502, "invalid_advisor_response"),
        ("confidence_over_one", 502, "invalid_advisor_response"),
    ]
    for mode, expected_status, expected_code in failure_cases:
        monkeypatch.setenv("AUTOCHECK_ADVISOR_MODE", mode)
        resp = client.post(f"/checks/{job_id}/advisory")
        assert resp.status_code == expected_status
        assert resp.json()["error"]["code"] == expected_code
        # Предложение не сохранено
        assert client.get(f"/checks/{job_id}/advisory").status_code == 404
        # Подтвердить недействительное предложение нельзя
        dec = client.post(
            f"/checks/{job_id}/advisory/decision",
            json={"advisory_id": "fake", "decision": "accept", "comment": "Попытка"},
        )
        assert dec.status_code == 404

    # После устранения сбоя корректный ответ сохраняется
    monkeypatch.setenv("AUTOCHECK_ADVISOR_MODE", "normal")
    recovered = client.post(f"/checks/{job_id}/advisory")
    assert recovered.status_code == 201
    assert recovered.json()["advisory"]["action"] == "approve_and_merge"


def test_prompt_injection_auto_confirm_field_is_rejected(client, monkeypatch):
    """8.5.7: попытка mock-агента вернуть поле решения оператора (автоподтверждение) отклоняется."""
    job_id = _create_passed_job(client)
    monkeypatch.setenv("AUTOCHECK_ADVISOR_MODE", "prompt_injection_decision")

    resp = client.post(f"/checks/{job_id}/advisory")
    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "invalid_advisor_response"
    assert client.get(f"/checks/{job_id}/advisory").status_code == 404


def test_advisory_and_decision_preserve_job_outcome_and_external_call_count(client, monkeypatch):
    """8.5.8: анализ и принятие совета не меняют исход Job и не увеличивают число вызовов GitHub API."""
    with FakeGitHubServer() as server:
        server.mode = "corrupted_files_payload"
        monkeypatch.setenv("AUTOCHECK_GITHUB_URL", server.base_url)

        created = client.post(
            "/checks",
            headers={"Idempotency-Key": "p8-preserve-1"},
            json={
                "repo": "AIProgramIngeneering2026/Zadania",
                "pr_number": 88,
                "head_sha": "sha-p8-ext",
                "checks": ["structure"],
                "params": {"structure": {"root": "teams/emotion/"}},
            },
        )
        assert created.status_code == 201
        job_before = created.json()
        assert job_before["status"] == Status.ERROR.value
        assert job_before["error_reason"] == "bad_github_response"
        calls_before = server.request_count

        adv = client.post(f"/checks/{job_before['id']}/advisory")
        assert adv.status_code == 201
        assert adv.json()["advisory"]["action"] == "check_github_status"

        dec = client.post(
            f"/checks/{job_before['id']}/advisory/decision",
            json={
                "advisory_id": adv.json()["advisory"]["id"],
                "decision": "accept",
                "comment": "Проверю контракт ответа GitHub API",
            },
        )
        assert dec.status_code == 201

        job_after = client.get(f"/checks/{job_before['id']}").json()
        assert job_after == job_before
        assert server.request_count == calls_before
