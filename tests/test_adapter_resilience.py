"""Тесты ограничения ожидания и ограниченных повторов (пункты 6.4 и 6.5)."""
from __future__ import annotations

import httpx
import pytest

from autocheck.adapters.github import GitHubAdapter
from autocheck.adapters.resilience import ResilientExecutor, RetryPolicy, TimeoutBudget
from autocheck.api.deps import build_registry
from autocheck.core.check import Check, Status
from autocheck.core.dispatcher import Dispatcher
from autocheck.core.tool import BadSourceResponse, PullRequestNotFound, SourceUnavailable

VALID_HEADERS = {
    "Content-Type": "application/json; charset=utf-8",
    "X-GitHub-Media-Type": "github.v3; format=json",
}


def test_attempt_timeout_ends_check_with_github_unavailable():
    """6.4: зависший/медленный ответ прерывается по attempt_timeout -> Check завершается error."""
    attempts = 0

    def slow_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("timed out")

    executor = ResilientExecutor(
        budget=TimeoutBudget(attempt_timeout=0.2, total_timeout=1.0),
        policy=RetryPolicy(max_retries=1, backoff_base=0.01),
        sleep=lambda _: None,
    )
    client = httpx.Client(transport=httpx.MockTransport(slow_handler))
    adapter = GitHubAdapter(
        "org/repo",
        11,
        base_url="https://fake-github.local",
        client=client,
        executor=executor,
    )

    check = Check(
        repo="org/repo",
        pr_number=11,
        checks=("structure",),
        params={"structure": {"root": "teams/emotion/"}},
    )
    status = Dispatcher(build_registry()).run(check, adapter, "sha-1")
    assert status is Status.ERROR
    assert check.error_reason == "github_unavailable"
    assert attempts == 2


def test_total_timeout_budget_stops_retries_before_exceeding_deadline():
    """6.4: общий предел ожидания (total_timeout) останавливает операцию при медленных ответах."""
    now = [0.0]

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(dt: float) -> None:
        now[0] += dt

    attempts = 0

    def slow_503(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        # каждая попытка «съедает» 0.6 сек
        now[0] += 0.6
        return httpx.Response(503, headers=VALID_HEADERS, json={"message": "busy"})

    executor = ResilientExecutor(
        budget=TimeoutBudget(attempt_timeout=1.0, total_timeout=1.0),
        policy=RetryPolicy(max_retries=5, backoff_base=0.5),
        clock=fake_clock,
        sleep=fake_sleep,
    )
    client = httpx.Client(transport=httpx.MockTransport(slow_503))
    adapter = GitHubAdapter(
        "org/repo",
        12,
        base_url="https://fake-github.local",
        client=client,
        executor=executor,
    )

    with pytest.raises(SourceUnavailable):
        adapter.list_files()
    # После 1-й попытки осталось 0.4s < delay 0.5s -> повтор не запускается
    assert attempts == 1


def test_temporary_503_succeeds_on_allowed_retry():
    """6.5: временный сбой (503) повторяется в пределах лимита, повторный вызов успешен."""
    calls = 0

    def flaky_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, headers=VALID_HEADERS, json={"message": "temporary"})
        return httpx.Response(
            200,
            headers=VALID_HEADERS,
            json=[{"filename": "teams/emotion/p6.md", "status": "added"}],
        )

    executor = ResilientExecutor(
        budget=TimeoutBudget(attempt_timeout=1.0, total_timeout=3.0),
        policy=RetryPolicy(max_retries=2, backoff_base=0.01),
        sleep=lambda _: None,
    )
    client = httpx.Client(transport=httpx.MockTransport(flaky_handler))
    adapter = GitHubAdapter(
        "org/repo",
        13,
        base_url="https://fake-github.local",
        client=client,
        executor=executor,
    )

    check = Check(
        repo="org/repo",
        pr_number=13,
        checks=("structure",),
        params={"structure": {"root": "teams/emotion/"}},
    )
    status = Dispatcher(build_registry()).run(check, adapter, "sha-1")
    assert status is Status.PASSED
    assert calls == 2


def test_non_retryable_failures_do_not_retry():
    """6.5: 404 и нарушение контракта (200 с text/plain) НЕ повторяются — ровно 1 попытка."""
    calls_404 = 0

    def handler_404(_request: httpx.Request) -> httpx.Response:
        nonlocal calls_404
        calls_404 += 1
        return httpx.Response(404, headers=VALID_HEADERS, json={"message": "Not Found"})

    executor = ResilientExecutor(
        budget=TimeoutBudget(attempt_timeout=1.0, total_timeout=3.0),
        policy=RetryPolicy(max_retries=3, backoff_base=0.01),
        sleep=lambda _: None,
    )
    adapter_404 = GitHubAdapter(
        "org/repo",
        404,
        base_url="https://fake-github.local",
        client=httpx.Client(transport=httpx.MockTransport(handler_404)),
        executor=executor,
    )
    with pytest.raises(PullRequestNotFound):
        adapter_404.list_files()
    assert calls_404 == 1

    calls_contract = 0

    def handler_bad_ct(_request: httpx.Request) -> httpx.Response:
        nonlocal calls_contract
        calls_contract += 1
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain", "X-GitHub-Media-Type": "github.v3"},
            content=b'[{"filename": "teams/emotion/p6.md", "status": "added"}]',
        )

    adapter_ct = GitHubAdapter(
        "org/repo",
        200,
        base_url="https://fake-github.local",
        client=httpx.Client(transport=httpx.MockTransport(handler_bad_ct)),
        executor=executor,
    )
    with pytest.raises(BadSourceResponse):
        adapter_ct.list_files()
    assert calls_contract == 1


def test_retry_exhaustion_returns_503_as_source_unavailable():
    """6.5: при постоянном 503 делается ровно 1 + max_retries попыток, затем SourceUnavailable."""
    calls = 0

    def always_503(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, headers=VALID_HEADERS, json={"message": "down"})

    executor = ResilientExecutor(
        budget=TimeoutBudget(attempt_timeout=1.0, total_timeout=5.0),
        policy=RetryPolicy(max_retries=2, backoff_base=0.01),
        sleep=lambda _: None,
    )
    adapter = GitHubAdapter(
        "org/repo",
        503,
        base_url="https://fake-github.local",
        client=httpx.Client(transport=httpx.MockTransport(always_503)),
        executor=executor,
    )
    with pytest.raises(SourceUnavailable):
        adapter.list_files()
    assert calls == 3


def test_post_side_effect_retries_only_with_idempotency_key():
    """6.5: для POST (побочный эффект) повтор без Idempotency-Key запрещён, с ключом — разрешён."""
    calls_without_key = 0

    def flaky_post_no_key(_request: httpx.Request) -> httpx.Response:
        nonlocal calls_without_key
        calls_without_key += 1
        return httpx.Response(503, headers=VALID_HEADERS, json={"message": "temporary"})

    executor = ResilientExecutor(
        budget=TimeoutBudget(attempt_timeout=1.0, total_timeout=5.0),
        policy=RetryPolicy(max_retries=2, backoff_base=0.01),
        sleep=lambda _: None,
    )
    client_no_key = httpx.Client(transport=httpx.MockTransport(flaky_post_no_key))
    resp = executor(
        client_no_key,
        "POST",
        "https://fake-github.local/repos/org/repo/issues/1/comments",
        json={"body": "check passed"},
    )
    assert resp.status_code == 503
    assert calls_without_key == 1

    calls_with_key = 0

    def flaky_post_with_key(request: httpx.Request) -> httpx.Response:
        nonlocal calls_with_key
        calls_with_key += 1
        assert request.headers["Idempotency-Key"] == "comment-key-1"
        if calls_with_key == 1:
            return httpx.Response(503, headers=VALID_HEADERS, json={"message": "temporary"})
        return httpx.Response(201, headers=VALID_HEADERS, json={"id": 101})

    client_with_key = httpx.Client(transport=httpx.MockTransport(flaky_post_with_key))
    resp_ok = executor(
        client_with_key,
        "POST",
        "https://fake-github.local/repos/org/repo/issues/1/comments",
        json={"body": "check passed"},
        idempotency_key="comment-key-1",
    )
    assert resp_ok.status_code == 201
    assert calls_with_key == 2


def test_budget_already_expired_raises_immediately():
    """6.4: если бюджет времени уже исчерпан до попытки, выбрасывается SourceUnavailable."""
    budget = TimeoutBudget(attempt_timeout=1.0, total_timeout=1.0)
    with pytest.raises(SourceUnavailable):
        budget.next_attempt_timeout(started_at=10.0, now=11.5)
