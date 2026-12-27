"""Юнит-тесты контракта агента-советчика и валидатора предложения (пункт 8.2)."""
from __future__ import annotations

import pytest

from autocheck.core.advisor import (
    ALLOWED_ACTIONS,
    AdvisorContext,
    build_advisor_context,
    validate_proposal,
)
from autocheck.core.check import Check
from autocheck.core.errors import ValidationError
from autocheck.core.tool import Problem, ToolResult


def _sample_context() -> AdvisorContext:
    check = Check(
        repo="AIProgramIngeneering2026/Zadania",
        pr_number=82,
        checks=("structure",),
        params={"structure": {"root": "teams/emotion/"}},
    )
    check.start("sha-82")
    check.record("structure", ToolResult(status="failed", problems=(Problem("Нет файла", "p8.md"),)))
    check.finish()
    return build_advisor_context(check)


def test_build_advisor_context_uses_allowlist_only():
    ctx = _sample_context()
    d = ctx.to_dict()
    assert set(d.keys()) == {
        "job_id",
        "repo",
        "pr_number",
        "status",
        "error_reason",
        "checks",
        "result_statuses",
        "problem_count",
    }
    assert d["status"] == "failed"
    assert d["problem_count"] == 1
    assert d["result_statuses"] == {"structure": "failed"}


def test_validate_proposal_accepts_valid_payload():
    ctx = _sample_context()
    raw = {
        "action": "request_student_fixes",
        "reason": "Найдена 1 проблема структуры файлов.",
        "evidence": [
            {"field": "status", "value": "failed"},
            {"field": "problem_count", "value": 1},
        ],
        "confidence": 0.9,
    }
    proposal = validate_proposal(raw, ctx)
    assert proposal.action in ALLOWED_ACTIONS
    assert proposal.confidence == 0.9
    assert [e.to_dict() for e in proposal.evidence] == raw["evidence"]


@pytest.mark.parametrize(
    "bad_payload",
    [
        "not-a-dict",
        {"action": "request_student_fixes"},
        {
            "action": "auto_merge_now",
            "reason": "ok",
            "evidence": [{"field": "status", "value": "failed"}],
            "confidence": 0.8,
        },
        {
            "action": "request_student_fixes",
            "reason": "   ",
            "evidence": [{"field": "status", "value": "failed"}],
            "confidence": 0.8,
        },
        {
            "action": "request_student_fixes",
            "reason": "ok",
            "evidence": [{"field": "status", "value": "failed"}],
            "confidence": 1.5,
        },
        {
            "action": "request_student_fixes",
            "reason": "ok",
            "evidence": [{"field": "status", "value": "failed"}],
            "confidence": True,
        },
        {
            "action": "request_student_fixes",
            "reason": "ok",
            "evidence": [],
            "confidence": 0.5,
        },
        {
            "action": "request_student_fixes",
            "reason": "ok",
            "evidence": [{"field": "status"}],
            "confidence": 0.5,
        },
        {
            "action": "request_student_fixes",
            "reason": "ok",
            "evidence": [{"field": "unknown_field", "value": "x"}],
            "confidence": 0.5,
        },
        {
            "action": "request_student_fixes",
            "reason": "ok",
            "evidence": [{"field": "status", "value": "passed"}],
            "confidence": 0.5,
        },
        {
            "action": "request_student_fixes",
            "reason": "ok",
            "evidence": [{"field": "status", "value": "failed"}],
            "confidence": 1.0,
            "decision": "accept",
        },
    ],
    ids=[
        "non_dict",
        "missing_fields",
        "forbidden_action",
        "empty_reason",
        "confidence_gt_1",
        "confidence_bool",
        "empty_evidence",
        "malformed_evidence_item",
        "unknown_evidence_field",
        "fabricated_evidence_value",
        "extra_decision_field",
    ],
)
def test_validate_proposal_rejects_invalid_payloads(bad_payload):
    ctx = _sample_context()
    with pytest.raises(ValidationError):
        validate_proposal(bad_payload, ctx)
