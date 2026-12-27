"""Юнит-тесты mock-агента и базовых веток AdvisoryService (пункты 8.3 и 8.4)."""
from __future__ import annotations

import pytest

from autocheck.adapters.mock_advisor import AdvisorTimeoutError, MockAdvisorTool
from autocheck.core.advisor import AdvisorContext, validate_proposal
from tests.conftest import good_request


def _ctx(status: str = "passed", error_reason: str | None = None, problem_count: int = 0) -> AdvisorContext:
    return AdvisorContext(
        job_id="job-1",
        repo="org/repo",
        pr_number=1,
        status=status,
        error_reason=error_reason,
        checks=("structure",),
        result_statuses={"structure": status},
        problem_count=problem_count,
    )


def test_mock_advisor_normal_modes_pass_validation():
    tool = MockAdvisorTool()
    for ctx, expected_action in [
        (_ctx("passed"), "approve_and_merge"),
        (_ctx("failed", problem_count=2), "request_student_fixes"),
        (_ctx("error", error_reason="github_unavailable"), "check_github_status"),
        (_ctx("error", error_reason="internal_crash"), "escalate_to_instructor"),
        (_ctx("cancelled"), "manual_review"),
    ]:
        raw = tool.advise(ctx)
        proposal = validate_proposal(raw, ctx)
        assert proposal.action == expected_action


def test_mock_advisor_failure_modes():
    ctx = _ctx("passed")
    with pytest.raises(AdvisorTimeoutError):
        MockAdvisorTool(mode="timeout").advise(ctx)
    assert MockAdvisorTool(mode="forbidden_action").advise(ctx)["action"] == "delete_repository"
    assert MockAdvisorTool(mode="fabricated_evidence").advise(ctx)["evidence"][0]["value"] == "invented_status"
    assert MockAdvisorTool(mode="confidence_over_one").advise(ctx)["confidence"] > 1.0
    assert "decision" in MockAdvisorTool(mode="prompt_injection_decision").advise(ctx)


def test_advisory_service_validation_and_idempotency_paths(client):
    # Неизвестный ID
    assert client.post("/checks/missing/advisory").status_code == 404
    assert client.get("/checks/missing/advisory").status_code == 404
    assert (
        client.post(
            "/checks/missing/advisory/decision",
            json={"advisory_id": "x", "decision": "accept", "comment": "ok"},
        ).status_code
        == 404
    )

    resp = client.post("/checks", json=good_request())
    job_id = resp.json()["id"]
    adv = client.post(f"/checks/{job_id}/advisory").json()["advisory"]

    # Повторный запрос анализа возвращает тот же ID (200)
    again = client.post(f"/checks/{job_id}/advisory")
    assert again.status_code == 200
    assert again.json()["advisory"]["id"] == adv["id"]

    # Неверные параметры решения
    assert (
        client.post(
            f"/checks/{job_id}/advisory/decision",
            json={"advisory_id": adv["id"], "decision": "maybe", "comment": "ok"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/checks/{job_id}/advisory/decision",
            json={"advisory_id": adv["id"], "decision": "accept", "comment": "   "},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/checks/{job_id}/advisory/decision",
            json={"advisory_id": "wrong-id", "decision": "accept", "comment": "ok"},
        ).status_code
        == 400
    )

    # Принятие + повтор + конфликт
    first = client.post(
        f"/checks/{job_id}/advisory/decision",
        json={"advisory_id": adv["id"], "decision": "accept", "comment": "Ок"},
    )
    assert first.status_code == 201
    replay = client.post(
        f"/checks/{job_id}/advisory/decision",
        json={"advisory_id": adv["id"], "decision": "accept", "comment": "Ок"},
    )
    assert replay.status_code == 200
    assert replay.json()["decision"]["decided_at"] == first.json()["decision"]["decided_at"]

    conflict = client.post(
        f"/checks/{job_id}/advisory/decision",
        json={"advisory_id": adv["id"], "decision": "reject", "comment": "Передумал"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "decision_conflict"
