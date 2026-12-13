"""Ограничение ожидания и ограниченные повторы для адаптера GitHub API (пункты 6.4 и 6.5)."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

import httpx

from autocheck.core.tool import SourceUnavailable

RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(frozen=True)
class TimeoutBudget:
    """Таймаут одной попытки и общий предел ожидания всей операции."""

    attempt_timeout: float = 2.0
    total_timeout: float = 5.0

    def remaining(self, started_at: float, now: float) -> float:
        return self.total_timeout - (now - started_at)

    def next_attempt_timeout(self, started_at: float, now: float) -> float:
        rem = self.remaining(started_at, now)
        if rem <= 0:
            raise SourceUnavailable("превышен общий предел ожидания операции")
        return min(self.attempt_timeout, rem)


@dataclass(frozen=True)
class RetryPolicy:
    """Правила повторов: причины, лимит попыток и защита от дубликатов для POST."""

    max_retries: int = 2
    backoff_base: float = 0.05
    retryable_statuses: frozenset[int] = RETRYABLE_STATUSES

    def can_retry_method(self, method: str, idempotency_key: str | None) -> bool:
        upper = method.upper()
        if upper in SAFE_METHODS:
            return True
        # Для операций с побочным эффектом (например, POST комментария) повтор допустим
        # только при наличии ключа идемпотентности, который поддерживает внешний сервис.
        return bool(idempotency_key)

    def should_retry_status(self, status_code: int) -> bool:
        return status_code in self.retryable_statuses

    def delay_for(self, attempt_index: int) -> float:
        return self.backoff_base * (2**attempt_index)


class ResilientExecutor:
    """Выполняет HTTP-запрос с учётом таймаута попытки, общего дедлайна и политики повторов.

    Передаётся в GitHubAdapter(executor=ResilientExecutor(...)) или вызывается напрямую.
    """

    def __init__(
        self,
        budget: TimeoutBudget | None = None,
        policy: RetryPolicy | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._budget = budget or TimeoutBudget()
        self._policy = policy or RetryPolicy()
        self._clock = clock
        self._sleep = sleep

    def __call__(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: object | None = None,
        idempotency_key: str | None = None,
    ) -> httpx.Response:
        started_at = self._clock()
        req_headers = dict(headers or {})
        if idempotency_key:
            req_headers["Idempotency-Key"] = idempotency_key

        max_attempts = 1 + (
            self._policy.max_retries
            if self._policy.can_retry_method(method, idempotency_key)
            else 0
        )

        last_response: httpx.Response | None = None
        last_error: Exception | None = None

        for attempt in range(max_attempts):
            attempt_timeout = self._budget.next_attempt_timeout(started_at, self._clock())
            try:
                response = client.request(
                    method,
                    url,
                    headers=req_headers,
                    json=json,
                    timeout=attempt_timeout,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt + 1 >= max_attempts:
                    raise SourceUnavailable(f"сбой связи/таймаут после {attempt + 1} попыток: {exc}") from exc
                self._wait_before_retry(started_at, attempt)
                continue

            if self._policy.should_retry_status(response.status_code):
                last_response = response
                if attempt + 1 >= max_attempts:
                    return response
                self._wait_before_retry(started_at, attempt)
                continue

            # Успешный ответ (200) или неповторяемый статус (4xx, кроме 429): возвращаем сразу без повторов
            return response

        if last_response is not None:  # pragma: no cover
            return last_response
        raise SourceUnavailable(f"операция не завершилась: {last_error}")  # pragma: no cover

    def _wait_before_retry(self, started_at: float, attempt: int) -> None:
        delay = self._policy.delay_for(attempt)
        remaining = self._budget.remaining(started_at, self._clock())
        if remaining <= 0 or delay >= remaining:
            raise SourceUnavailable("исчерпан общий предел ожидания перед повтором")
        self._sleep(delay)
