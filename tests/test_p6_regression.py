"""Интеграционные тесты с управляемым fake-сервером и регрессионный тест (пункты 6.3 и 6.6)."""
from __future__ import annotations

import pytest

from autocheck.adapters.github import GitHubAdapter
from autocheck.api.deps import build_registry
from autocheck.core.check import Check, Status
from autocheck.core.dispatcher import Dispatcher

from tests.fake_github import FakeGitHubServer


@pytest.fixture()
def fake_github():
    with FakeGitHubServer() as server:
        yield server


def test_fake_github_end_to_end_via_api(client, monkeypatch, fake_github):
    """6.6: POST /checks с AUTOCHECK_GITHUB_URL ходит в локальный fake-сервер без токенов."""
    monkeypatch.setenv("AUTOCHECK_GITHUB_URL", fake_github.base_url)

    resp = client.post(
        "/checks",
        headers={"Idempotency-Key": "fake-e2e-1"},
        json={
            "repo": "AIProgramIngeneering2026/Zadania",
            "pr_number": 55,
            "head_sha": "abc123",
            "checks": ["structure", "sections"],
            "params": {
                "structure": {"root": "teams/emotion/"},
                "sections": {"template": "templates/p6.md"},
            },
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["status"] == "passed"
    assert data["results"]["structure"]["status"] == "passed"
    assert data["results"]["sections"]["status"] == "passed"
    assert fake_github.request_count == 4


def test_regression_200_ok_with_missing_filename_fails_check_safely(client, monkeypatch, fake_github):
    """6.3 (регрессия): 200 OK + валидные заголовки + JSON-массив без поля filename.

    Проект обязан завершить Проверку предусмотренной ошибкой bad_github_response
    и не выдавать пользователю статус passed.
    """
    fake_github.mode = "corrupted_files_payload"
    monkeypatch.setenv("AUTOCHECK_GITHUB_URL", fake_github.base_url)

    resp = client.post(
        "/checks",
        headers={"Idempotency-Key": "regression-6-3"},
        json={
            "repo": "AIProgramIngeneering2026/Zadania",
            "pr_number": 56,
            "head_sha": "abc123",
            "checks": ["structure"],
            "params": {"structure": {"root": "teams/emotion/"}},
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["status"] == "error"
    assert data["error_reason"] == "bad_github_response"
    assert data["results"]["structure"]["status"] == "error"
    assert data["results"]["structure"]["error_reason"] == "bad_github_response"


def test_fake_github_bad_content_type_and_missing_header(fake_github):
    """6.6: fake-сервер воспроизводит нарушение HTTP-контракта при валидном JSON-теле."""
    for mode in ("bad_content_type", "missing_header"):
        fake_github.mode = mode
        adapter = GitHubAdapter("org/repo", 10, base_url=fake_github.base_url)
        check = Check(
            repo="org/repo",
            pr_number=10,
            checks=("structure",),
            params={"structure": {"root": "teams/emotion/"}},
        )
        status = Dispatcher(build_registry()).run(check, adapter, "sha-1")
        assert status is Status.ERROR
        assert check.error_reason == "bad_github_response"


def test_fake_github_slow_response_triggers_timeout(fake_github):
    """6.6 + 6.4: fake-сервер воспроизводит медленный ответ, адаптер завершает операцию по таймауту."""
    fake_github.delay_s = 0.4
    adapter = GitHubAdapter("org/repo", 10, base_url=fake_github.base_url, timeout=0.1)
    check = Check(
        repo="org/repo",
        pr_number=10,
        checks=("structure",),
        params={"structure": {"root": "teams/emotion/"}},
    )
    status = Dispatcher(build_registry()).run(check, adapter, "sha-1")
    assert status is Status.ERROR
    assert check.error_reason == "github_unavailable"
