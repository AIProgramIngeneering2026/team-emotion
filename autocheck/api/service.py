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
from autocheck.core.check import Check, Status
from autocheck.core.dispatcher import Dispatcher
from autocheck.core.memory import InMemorySource
from autocheck.core.registry import Registry
from autocheck.core.tool import PullRequestSource
from autocheck.logging_utils import emit_event, get_correlation_id
from autocheck.storage.repository import SqlCheckRepository

from .errors import ApiError
from .schemas import CheckCreate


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
