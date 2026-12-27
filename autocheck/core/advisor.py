"""Контракт агента-советчика и строгая проверка его ответа (пункт 8.2).

Ядро не зависит от HTTP и БД: формирует безопасный контекст по белому списку
полей и проверяет ответ Tool до сохранения.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from .check import Check
from .errors import ValidationError

ALLOWED_ACTIONS: frozenset[str] = frozenset(
    {
        "approve_and_merge",
        "request_student_fixes",
        "check_github_status",
        "escalate_to_instructor",
        "manual_review",
    }
)

ALLOWED_DECISIONS: frozenset[str] = frozenset({"accept", "reject"})

_EXPECTED_PROPOSAL_KEYS: frozenset[str] = frozenset(
    {"action", "reason", "evidence", "confidence"}
)


@dataclass(frozen=True)
class AdvisorContext:
    """Разрешённые поля завершённой Проверки, передаваемые агенту (без секретов и текстов PR)."""

    job_id: str
    repo: str
    pr_number: int
    status: str
    error_reason: str | None
    checks: tuple[str, ...]
    result_statuses: dict[str, str]
    problem_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "repo": self.repo,
            "pr_number": self.pr_number,
            "status": self.status,
            "error_reason": self.error_reason,
            "checks": list(self.checks),
            "result_statuses": dict(self.result_statuses),
            "problem_count": self.problem_count,
        }


@dataclass(frozen=True)
class EvidenceItem:
    field: str
    value: Any

    def to_dict(self) -> dict[str, Any]:
        return {"field": self.field, "value": self.value}


@dataclass(frozen=True)
class AdvisorProposal:
    """Валидированное предложение агента (хранится отдельно от решения оператора)."""

    action: str
    reason: str
    evidence: tuple[EvidenceItem, ...]
    confidence: float


@dataclass(frozen=True)
class StoredAdvisory:
    id: str
    check_id: str
    status: str  # "pending_decision" | "decided"
    action: str
    reason: str
    evidence: tuple[EvidenceItem, ...]
    confidence: float
    created_at: datetime


@dataclass(frozen=True)
class OperatorDecision:
    advisory_id: str
    check_id: str
    decision: str  # "accept" | "reject"
    comment: str
    decided_at: datetime


class AdvisorTool(Protocol):
    """Контракт Tool для генерации совета по завершённой Проверке."""

    def advise(self, context: AdvisorContext) -> dict[str, Any]: ...


def build_advisor_context(check: Check) -> AdvisorContext:
    """Собирает контекст для агента строго по allowlist полей без секретов и файлов PR."""
    result_statuses = {name: res.status for name, res in check.results.items()}
    problem_count = sum(len(res.problems) for res in check.results.values())
    return AdvisorContext(
        job_id=check.id,
        repo=check.repo,
        pr_number=check.pr_number,
        status=check.status.value,
        error_reason=check.error_reason,
        checks=tuple(check.checks),
        result_statuses=result_statuses,
        problem_count=problem_count,
    )


def validate_proposal(raw: Any, context: AdvisorContext) -> AdvisorProposal:
    """Проверяет схему, закрытый список действий, диапазон уверенности и факты в evidence.

    Отклоняет любые лишние поля (в т. ч. попытки подмены решения оператора или статуса Job).
    """
    if not isinstance(raw, dict):
        raise ValidationError("Ответ агента должен быть JSON-объектом")

    keys = set(raw.keys())
    extra = sorted(keys - _EXPECTED_PROPOSAL_KEYS)
    if extra:
        raise ValidationError(
            "Ответ агента содержит запрещённые или лишние поля",
            extra_fields=extra,
        )
    missing = sorted(_EXPECTED_PROPOSAL_KEYS - keys)
    if missing:
        raise ValidationError(
            "В ответе агента отсутствуют обязательные поля",
            missing_fields=missing,
        )

    action = raw["action"]
    if not isinstance(action, str) or action not in ALLOWED_ACTIONS:
        raise ValidationError(
            "Недопустимое действие в предложении агента",
            action=action,
        )

    reason = raw["reason"]
    if not isinstance(reason, str) or not reason.strip():
        raise ValidationError("Обоснование совета (reason) должно быть непустой строкой")

    confidence = raw["confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValidationError("Поле confidence должно быть числом от 0 до 1")
    conf_val = float(confidence)
    if conf_val < 0.0 or conf_val > 1.0:
        raise ValidationError(
            "Поле confidence выходит за пределы [0, 1]",
            confidence=conf_val,
        )

    raw_evidence = raw["evidence"]
    if not isinstance(raw_evidence, list) or not raw_evidence:
        raise ValidationError("Поле evidence должно содержать хотя бы один проверяемый факт")

    ctx_dict = context.to_dict()
    verified_items: list[EvidenceItem] = []
    for item in raw_evidence:
        if not isinstance(item, dict) or set(item.keys()) != {"field", "value"}:
            raise ValidationError("Каждый элемент evidence должен содержать только поля field и value")
        field = item["field"]
        value = item["value"]
        if not isinstance(field, str) or field not in ctx_dict:
            raise ValidationError(
                "Факт в evidence ссылается на неизвестное поле контекста",
                field=field,
            )
        if ctx_dict[field] != value:
            raise ValidationError(
                "Значение факта в evidence не совпадает с переданным контекстом",
                field=field,
                expected=ctx_dict[field],
                actual=value,
            )
        verified_items.append(EvidenceItem(field=field, value=value))

    return AdvisorProposal(
        action=action,
        reason=reason.strip(),
        evidence=tuple(verified_items),
        confidence=conf_val,
    )
