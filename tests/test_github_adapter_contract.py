"""Тесты адаптера GitHub API и проверки HTTP-контракта (пункты 6.1 и 6.2)."""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from autocheck.adapters import GitHubAdapter, parse_file_content, parse_pr_files
from autocheck.api.deps import build_registry
from autocheck.api.schemas import CheckCreate
from autocheck.api.service import CheckService
from autocheck.core.check import Check, Status
from autocheck.core.dispatcher import Dispatcher
from autocheck.core.tool import (
    BadSourceResponse,
    FileTooLarge,
    PullRequestNotFound,
    PullRequestTooLarge,
    SourceUnavailable,
)
from autocheck.storage.db import session_scope
from autocheck.storage.repository import SqlCheckRepository

VALID_HEADERS = {
    "Content-Type": "application/json; charset=utf-8",
    "X-GitHub-Media-Type": "github.v3; format=json",
}


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_github_adapter_happy_path_runs_check_through_dispatcher():
    """6.1: адаптер получает файлы PR и их содержимое, Dispatcher завершает Check как passed."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-token"
        if request.url.path == "/repos/org/repo/pulls/42/files":
            return httpx.Response(
                200,
                headers=VALID_HEADERS,
                json=[{"filename": "teams/emotion/p6.md", "status": "added"}],
            )
        if request.url.path == "/repos/org/repo/contents/templates/p6.md":
            return httpx.Response(
                200,
                headers=VALID_HEADERS,
                json={"encoding": "base64", "size": 24, "content": _b64("## Итог\nТекст\n")},
            )
        if request.url.path == "/repos/org/repo/contents/teams/emotion/p6.md":
            return httpx.Response(
                200,
                headers=VALID_HEADERS,
                json={"encoding": "base64", "size": 32, "content": _b64("## Итог\nГотово!\n")},
            )
        return httpx.Response(404, headers=VALID_HEADERS, json={"message": "Not Found"})

    client = _make_client(handler)
    adapter = GitHubAdapter(
        "org/repo",
        42,
        "sha-123",
        base_url="https://fake-github.local",
        token="test-token",
        client=client,
    )
    assert adapter.base_url == "https://fake-github.local"

    check = Check(
        repo="org/repo",
        pr_number=42,
        checks=("structure", "sections"),
        params={
            "structure": {"root": "teams/emotion/"},
            "sections": {"template": "templates/p6.md"},
        },
    )
    status = Dispatcher(build_registry()).run(check, adapter, "sha-123")
    assert status is Status.PASSED
    assert check.results["structure"].status == "passed"
    assert check.results["sections"].status == "passed"


def test_check_service_uses_source_factory_with_github_adapter(migrated_db):
    """6.1: CheckService выполняет операцию проекта через GitHubAdapter и сохраняет результат."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers=VALID_HEADERS,
            json=[{"filename": "teams/emotion/p6.md", "status": "added"}],
        )

    http_client = _make_client(handler)
    session = session_scope()
    try:
        service = CheckService(
            SqlCheckRepository(session),
            build_registry(),
            source_factory=lambda b: GitHubAdapter(
                b.repo, b.pr_number, b.head_sha, base_url="https://fake-github.local", client=http_client
            ),
        )
        body = CheckCreate(
            repo="org/repo",
            pr_number=7,
            checks=["structure"],
            params={"structure": {"root": "teams/emotion/"}},
        )
        check, created = service.create(body, idempotency_key="p6-key-1")
        assert created is True
        assert check.status is Status.PASSED
    finally:
        session.close()


@pytest.mark.parametrize(
    "status_code,headers",
    [
        # 6.2: тело — валидный читаемый JSON, но неверный Content-Type
        (200, {"Content-Type": "text/plain; charset=utf-8", "X-GitHub-Media-Type": "github.v3"}),
        # 6.2: тело — валидный читаемый JSON, но отсутствует Content-Type
        (200, {"X-GitHub-Media-Type": "github.v3"}),
        # 6.2: тело — валидный читаемый JSON, но отсутствует обязательный заголовок X-GitHub-Media-Type
        (200, {"Content-Type": "application/json"}),
        # 6.2: тело — валидный читаемый JSON, но неожиданный HTTP-статус (201 вместо 200)
        (201, VALID_HEADERS),
        # 6.2: 400 Bad Request
        (400, VALID_HEADERS),
    ],
)
def test_contract_violation_with_readable_json_body_returns_error(status_code, headers):
    """6.2: тело читается как валидный JSON, но HTTP-ответ нарушает контракт -> bad_github_response."""
    valid_json_bytes = json.dumps([{"filename": "teams/emotion/p6.md", "status": "added"}]).encode()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, headers=headers, content=valid_json_bytes)

    adapter = GitHubAdapter("org/repo", 10, base_url="https://fake-github.local", client=_make_client(handler))
    with pytest.raises(BadSourceResponse):
        adapter.list_files()

    check = Check(
        repo="org/repo",
        pr_number=10,
        checks=("structure",),
        params={"structure": {"root": "teams/emotion/"}},
    )
    status = Dispatcher(build_registry()).run(check, adapter, "sha-1")
    assert status is Status.ERROR
    assert check.error_reason == "bad_github_response"


def test_http_404_and_503_and_invalid_json_and_transport_error():
    """6.2: 404 -> PullRequestNotFound/KeyError, 503 -> SourceUnavailable, битый JSON -> BadSourceResponse."""
    not_found_client = _make_client(lambda _: httpx.Response(404, headers=VALID_HEADERS, json={}))
    adapter_404 = GitHubAdapter("org/repo", 99, base_url="https://fake.local", client=not_found_client)
    with pytest.raises(PullRequestNotFound):
        adapter_404.list_files()
    with pytest.raises(KeyError):
        adapter_404.read_file("missing.md")

    err_503_client = _make_client(lambda _: httpx.Response(503, headers=VALID_HEADERS, json={}))
    adapter_503 = GitHubAdapter("org/repo", 99, base_url="https://fake.local", client=err_503_client)
    with pytest.raises(SourceUnavailable):
        adapter_503.list_files()

    bad_json_client = _make_client(lambda _: httpx.Response(200, headers=VALID_HEADERS, content=b"{not-json"))
    adapter_bad_json = GitHubAdapter("org/repo", 99, base_url="https://fake.local", client=bad_json_client)
    with pytest.raises(BadSourceResponse):
        adapter_bad_json.list_files()

    def raise_connect(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network down")

    adapter_net = GitHubAdapter("org/repo", 99, base_url="https://fake.local", client=_make_client(raise_connect))
    with pytest.raises(SourceUnavailable):
        adapter_net.list_files()


def test_payload_parsers_reject_invalid_structures_and_limits():
    """Проверка граничных случаев parse_pr_files и parse_file_content."""
    with pytest.raises(BadSourceResponse):
        parse_pr_files({"not": "a list"})
    with pytest.raises(PullRequestTooLarge):
        parse_pr_files([{"filename": "a.md", "status": "added"}] * 3, max_files=2)
    with pytest.raises(BadSourceResponse):
        parse_pr_files(["not-a-dict"])
    with pytest.raises(BadSourceResponse):
        parse_pr_files([{"status": "added"}])
    with pytest.raises(BadSourceResponse):
        parse_pr_files([{"filename": "a.md", "status": "unknown_status"}])

    with pytest.raises(BadSourceResponse):
        parse_file_content(["not-a-dict"])
    with pytest.raises(FileTooLarge):
        parse_file_content({"encoding": "base64", "size": 200, "content": _b64("hi")}, max_bytes=10)
    with pytest.raises(BadSourceResponse):
        parse_file_content({"encoding": "plain", "content": "hi"})
    with pytest.raises(BadSourceResponse):
        parse_file_content({"encoding": "base64", "content": "!!!not-base64!!!"})
    with pytest.raises(FileTooLarge):
        parse_file_content({"encoding": "base64", "content": _b64("0123456789abcdef")}, max_bytes=5)
    with pytest.raises(BadSourceResponse):
        parse_file_content({"encoding": "base64", "content": base64.b64encode(b"\xff\xfe").decode()})
