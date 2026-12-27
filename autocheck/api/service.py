"""Прослойка между HTTP и ядром: создать Проверку, прогнать Диспетчер, сохранить.

Идемпотентность и единая транзакция живут здесь. Правила переходов не дублируются —
они остаются в Job (core.check), сервис только вызывает start/record/finish через Dispatcher.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from typing import Callable

from autocheck.adapters.github import GitHubAdapter
from autocheck.adapters.mock_advisor import AdvisorTimeoutError
from autocheck.core.advisor import (
    ALLOWED_DECISIONS,
    AdvisorTool,
    OperatorDecision,
    StoredAdvisory,
    build_advisor_context,
    validate_proposal,
)
from autocheck.core.check import Check, Status
from autocheck.core.dispatcher import Dispatcher
from autocheck.core.errors import ValidationError
from autocheck.core.memory import InMemorySource
from autocheck.core.registry import Registry
from autocheck.core.tool import PullRequestSource
from autocheck.logging_utils import emit_event, get_correlation_id
from autocheck.storage.repository import SqlCheckRepository

from .errors import ApiError
from .schemas import CheckCreate, DecisionCreate


def request_hash(body: CheckCreate) -> str:
    """Канонический хеш тела запроса для идемпотентности."""
    payload = body.model_dump()
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


class CheckService:
    def __init__(
        self,
        repo: SqlCheckRepository,
        registry: Registry,
        source_factory: Callable[[CheckCreate], PullRequestSource] | None = None,
    ) -> None:
        self._repo = repo
        self._registry = registry
        self._dispatcher = Dispatcher(registry)
        self._source_factory = source_factory

    def _build_source(self, body: CheckCreate) -> PullRequestSource:
        if self._source_factory is not None:
            return self._source_factory(body)
        github_url = os.environ.get("AUTOCHECK_GITHUB_URL")
        if not body.files and github_url:
            return GitHubAdapter(
                repo=body.repo,
                pr_number=body.pr_number,
                head_sha=body.head_sha,
                base_url=github_url,
            )
        return InMemorySource(body.files, body.base)

    def create(self, body: CheckCreate, idempotency_key: str | None) -> tuple[Check, bool]:
        """Вернуть (Проверку, created). created=False — повтор по идемпотентному ключу."""
        digest = request_hash(body)

        if idempotency_key:
            existing = self._repo.find_idempotent(idempotency_key)
            if existing is not None:
                if existing.request_hash != digest:
                    raise ApiError(
                        409,
                        "idempotency_conflict",
                        "Ключ уже использован с другим телом запроса",
                        check_id=existing.check_id,
                    )
                prior = self._repo.get(existing.check_id)
                if prior is not None:
                    return prior, False

        # параметры и имена проверок валидирует ядро ДО создания Проверки
        self._registry.validate_request(body.checks, body.params)

        check = Check(
            repo=body.repo,
            pr_number=body.pr_number,
            checks=tuple(body.checks),
            params=body.params,
        )
        self._repo.add(check)

        if idempotency_key:
            # ключ фиксируем сразу после создания Проверки — повтор уже не создаст второй Job
            self._repo.save_idempotent(idempotency_key, digest, check.id)

        source = self._build_source(body)
        creation_cid = get_correlation_id()
        emit_event(
            "job_started",
            correlation_id=creation_cid,
            creation_correlation_id=creation_cid,
            job_id=check.id,
            operation="run_check",
            repo=check.repo,
            pr_number=check.pr_number,
            checks=list(check.checks),
        )
        self._dispatcher.run(check, source, body.head_sha)
        # смена состояния + запись результатов — одной транзакцией
        self._repo.save_run(check)
        outcome = check.status.value
        error_code = check.error_reason
        if check.status is Status.FAILED and not error_code:
            error_code = "check_failed"
        emit_event(
            "job_finished",
            level=logging.ERROR if check.status is Status.ERROR else logging.INFO,
            correlation_id=creation_cid,
            creation_correlation_id=creation_cid,
            job_id=check.id,
            operation="run_check",
            outcome=outcome,
            error_code=error_code,
        )
        return check, True

    def get(self, check_id: str) -> Check:
        check = self._repo.get(check_id)
        if check is None:
            emit_event(
                "job_status_queried",
                level=logging.WARNING,
                job_id=check_id,
                operation="get_check",
                outcome="not_found",
                error_code="not_found",
            )
            raise ApiError(404, "not_found", "Проверка не найдена")
        emit_event(
            "job_status_queried",
            job_id=check.id,
            operation="get_check",
            outcome=check.status.value,
        )
        return check

    def cancel(self, check_id: str) -> Check:
        check = self.get(check_id)
        check.cancel()  # переход валидирует Job; из финального состояния бросит invalid_transition
        self._repo.save_run(check)
        return check


class AdvisoryService:
    """Сервис предложений агента и решений оператора (пункты 8.3 и 8.4).

    Никогда не меняет исход/статус Job и не перезапускает внешние проверки.
    """

    def __init__(self, repo: SqlCheckRepository, advisor: AdvisorTool) -> None:
        self._repo = repo
        self._advisor = advisor

    def request_advisory(self, check_id: str) -> tuple[StoredAdvisory, OperatorDecision | None, bool]:
        """Запрашивает анализ завершённой Job. Возвращает (advisory, decision, created)."""
        check = self._repo.get(check_id)
        if check is None:
            emit_event(
                "advisory_rejected",
                level=logging.WARNING,
                job_id=check_id,
                operation="request_advisory",
                outcome="not_found",
                error_code="not_found",
            )
            raise ApiError(404, "not_found", "Проверка не найдена")

        if not check.is_final:
            emit_event(
                "advisory_rejected",
                level=logging.WARNING,
                job_id=check.id,
                operation="request_advisory",
                outcome="rejected",
                error_code="job_not_finished",
            )
            raise ApiError(
                409,
                "job_not_finished",
                "Анализ доступен только для завершённой Проверки",
                job_status=check.status.value,
            )

        existing = self._repo.get_advisory_by_check(check.id)
        if existing is not None:
            decision = self._repo.get_decision_by_advisory(existing.id)
            emit_event(
                "advisory_reused",
                job_id=check.id,
                advisory_id=existing.id,
                operation="request_advisory",
                outcome=existing.status,
            )
            return existing, decision, False

        context = build_advisor_context(check)
        emit_event(
            "advisory_requested",
            job_id=check.id,
            operation="request_advisory",
            job_status=context.status,
        )

        try:
            raw = self._advisor.advise(context)
        except (AdvisorTimeoutError, TimeoutError) as exc:
            emit_event(
                "advisory_failed",
                level=logging.ERROR,
                job_id=check.id,
                operation="request_advisory",
                outcome="error",
                error_code="advisor_timeout",
            )
            raise ApiError(504, "advisor_timeout", "Агент-советчик не ответил вовремя") from exc

        try:
            proposal = validate_proposal(raw, context)
        except ValidationError as exc:
            emit_event(
                "advisory_validation_failed",
                level=logging.WARNING,
                job_id=check.id,
                operation="request_advisory",
                outcome="rejected",
                error_code="invalid_advisor_response",
                reason=exc.message,
            )
            raise ApiError(
                502,
                "invalid_advisor_response",
                exc.message,
                **exc.details,
            ) from exc

        stored, created = self._repo.save_advisory_or_get_existing(check.id, proposal)
        decision = None if created else self._repo.get_decision_by_advisory(stored.id)
        emit_event(
            "advisory_created" if created else "advisory_reused",
            job_id=check.id,
            advisory_id=stored.id,
            operation="request_advisory",
            outcome=stored.status,
            action=stored.action,
        )
        return stored, decision, created

    def get_advisory(self, check_id: str) -> tuple[StoredAdvisory, OperatorDecision | None]:
        check = self._repo.get(check_id)
        if check is None:
            raise ApiError(404, "not_found", "Проверка не найдена")
        advisory = self._repo.get_advisory_by_check(check.id)
        if advisory is None:
            raise ApiError(404, "advisory_not_found", "Для этой Проверки предложение ещё не сформировано")
        decision = self._repo.get_decision_by_advisory(advisory.id)
        emit_event(
            "advisory_queried",
            job_id=check.id,
            advisory_id=advisory.id,
            operation="get_advisory",
            outcome=advisory.status,
        )
        return advisory, decision

    def decide_advisory(
        self, check_id: str, body: DecisionCreate
    ) -> tuple[StoredAdvisory, OperatorDecision, bool]:
        """Фиксирует окончательное решение оператора; повтор с теми же данными идемпотентен."""
        decision_val = body.decision.strip().lower()
        comment_val = body.comment.strip()
        if decision_val not in ALLOWED_DECISIONS:
            raise ApiError(
                400,
                "validation_error",
                "Поле decision должно быть 'accept' или 'reject'",
                decision=body.decision,
            )
        if not comment_val:
            raise ApiError(400, "validation_error", "Комментарий оператора обязателен и не может быть пустым")

        check = self._repo.get(check_id)
        if check is None:
            raise ApiError(404, "not_found", "Проверка не найдена")

        advisory = self._repo.get_advisory_by_check(check.id)
        if advisory is None:
            raise ApiError(404, "advisory_not_found", "Нельзя принять решение до появления предложения")

        if advisory.id != body.advisory_id:
            raise ApiError(
                400,
                "invalid_advisory_id",
                "Указан неверный идентификатор предложения для этой Проверки",
                expected=advisory.id,
            )

        stored_decision, created = self._repo.save_decision_or_get_existing(
            advisory.id, check.id, decision_val, comment_val
        )
        if not created:
            if stored_decision.decision != decision_val or stored_decision.comment != comment_val:
                emit_event(
                    "advisory_decision_conflict",
                    level=logging.WARNING,
                    job_id=check.id,
                    advisory_id=advisory.id,
                    operation="decide_advisory",
                    outcome="conflict",
                    error_code="decision_conflict",
                )
                raise ApiError(
                    409,
                    "decision_conflict",
                    "Решение по этому предложению уже зафиксировано с другими параметрами",
                    advisory_id=advisory.id,
                    existing_decision=stored_decision.decision,
                )
            refreshed = self._repo.get_advisory_by_check(check.id) or advisory
            emit_event(
                "advisory_decision_replayed",
                job_id=check.id,
                advisory_id=advisory.id,
                operation="decide_advisory",
                outcome=stored_decision.decision,
            )
            return refreshed, stored_decision, False

        refreshed = self._repo.get_advisory_by_check(check.id) or advisory
        emit_event(
            "advisory_decision_recorded",
            job_id=check.id,
            advisory_id=advisory.id,
            operation="decide_advisory",
            outcome=stored_decision.decision,
        )
        return refreshed, stored_decision, True
