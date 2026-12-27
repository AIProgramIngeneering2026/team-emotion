"""Тесты журнала анализа, решения оператора, отказа валидации и отсутствия секретов (пункт 8.6)."""
from __future__ import annotations

import json
import logging

from autocheck.logging_utils import LOGGER_NAME
from tests.conftest import good_request


def _events(caplog) -> list[dict]:
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == LOGGER_NAME]


def test_advisory_and_decision_logs_link_correlation_ids_and_hide_secrets(client, monkeypatch, caplog):
    """8.6: запрос анализа и решение имеют разные correlation_id, общие job_id и advisory_id; секретов нет."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    secret = "ghp_P8_SECRET_SHOULD_NOT_APPEAR_999"
    user_text = "PRIVATE_STUDENT_SUBMISSION_TEXT_P8"

    body = good_request()
    body["files"] = {"teams/emotion/p1.md": f"# Работа\n\n## Цель\n{user_text}\n\n## Итог\nесть\n"}
    created = client.post(
        "/checks",
        json=body,
        headers={"Authorization": f"Bearer {secret}", "X-Correlation-ID": "p8-create-001"},
    )
    job_id = created.json()["id"]

    # 1. Отказ проверки валидатора (запрещённое действие) фиксируется с причиной
    monkeypatch.setenv("AUTOCHECK_ADVISOR_MODE", "forbidden_action")
    bad = client.post(
        f"/checks/{job_id}/advisory",
        headers={"Authorization": f"Bearer {secret}", "X-Correlation-ID": "p8-bad-adv-002"},
    )
    assert bad.status_code == 502

    # 2. Успешный запрос анализа
    monkeypatch.setenv("AUTOCHECK_ADVISOR_MODE", "normal")
    ok_adv = client.post(
        f"/checks/{job_id}/advisory",
        headers={"Authorization": f"Bearer {secret}", "X-Correlation-ID": "p8-adv-003"},
    )
    assert ok_adv.status_code == 201
    advisory_id = ok_adv.json()["advisory"]["id"]

    # 3. Запись решения оператора с отдельным correlation_id
    ok_dec = client.post(
        f"/checks/{job_id}/advisory/decision",
        headers={"Authorization": f"Bearer {secret}", "X-Correlation-ID": "p8-dec-004"},
        json={
            "advisory_id": advisory_id,
            "decision": "accept",
            "comment": "Принимаю совет после ручной проверки",
        },
    )
    assert ok_dec.status_code == 201

    events = _events(caplog)

    failed_ev = next(
        e for e in events if e["event"] == "advisory_validation_failed" and e["job_id"] == job_id
    )
    assert failed_ev["correlation_id"] == "p8-bad-adv-002"
    assert failed_ev["error_code"] == "invalid_advisor_response"
    assert "reason" in failed_ev

    adv_ev = next(e for e in events if e["event"] == "advisory_created" and e["job_id"] == job_id)
    dec_ev = next(
        e for e in events if e["event"] == "advisory_decision_recorded" and e["job_id"] == job_id
    )

    assert adv_ev["correlation_id"] == "p8-adv-003"
    assert dec_ev["correlation_id"] == "p8-dec-004"
    assert adv_ev["correlation_id"] != dec_ev["correlation_id"]
    assert adv_ev["advisory_id"] == advisory_id
    assert dec_ev["advisory_id"] == advisory_id
    assert adv_ev["job_id"] == dec_ev["job_id"] == job_id

    raw = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret not in raw
    assert user_text not in raw
