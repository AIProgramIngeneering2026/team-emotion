"""Адаптер GitHub REST API (пункт 6.1): реализует протокол PullRequestSource."""
from __future__ import annotations

import os
from typing import Any, Callable
from urllib.parse import quote

import httpx

from autocheck.core.tool import PRFile, PullRequestNotFound, SourceUnavailable

from .contract import parse_file_content, parse_pr_files, validate_http_response

DEFAULT_GITHUB_URL = "https://api.github.com"

HttpExecutor = Callable[..., httpx.Response]


def _default_execute(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
) -> httpx.Response:
    try:
        return client.request(method, url, headers=headers)
    except httpx.HTTPError as exc:
        raise SourceUnavailable(f"сетевой сбой при обращении к GitHub API: {exc}") from exc


class GitHubAdapter:
    """Получает список файлов PR и их содержимое по HTTP через GitHub REST API.

    Адрес зависимости (base_url) можно подменить аргументом конструктора или
    переменной окружения AUTOCHECK_GITHUB_URL (для локального fake-сервера и CI).
    """

    def __init__(
        self,
        repo: str,
        pr_number: int,
        head_sha: str = "HEAD",
        *,
        base_url: str | None = None,
        token: str | None = None,
        client: httpx.Client | None = None,
        executor: HttpExecutor | None = None,
        timeout: float = 5.0,
        max_files: int = 300,
    ) -> None:
        self._repo = repo.strip("/")
        self._pr_number = pr_number
        self._head_sha = head_sha
        resolved_base = base_url or os.environ.get("AUTOCHECK_GITHUB_URL") or DEFAULT_GITHUB_URL
        self._base_url = resolved_base.rstrip("/")
        self._token = token
        self._client = client
        self._executor = executor or _default_execute
        self._timeout = timeout
        self._max_files = max_files

    @property
    def base_url(self) -> str:
        return self._base_url

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "AutoCheck/0.6",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _get(self, path: str, *, not_found_exc: type[Exception] = PullRequestNotFound) -> Any:
        url = f"{self._base_url}{path}"
        headers = self._headers()
        if self._client is not None:
            response = self._executor(self._client, "GET", url, headers=headers)
        else:
            with httpx.Client(timeout=self._timeout, trust_env=False) as client:
                response = self._executor(client, "GET", url, headers=headers)
        return validate_http_response(response, not_found_exc=not_found_exc)

    def list_files(self) -> list[PRFile]:
        payload = self._get(
            f"/repos/{self._repo}/pulls/{self._pr_number}/files",
            not_found_exc=PullRequestNotFound,
        )
        return parse_pr_files(payload, max_files=self._max_files)

    def read_file(self, path: str) -> str:
        encoded_path = quote(path.lstrip("/"), safe="/")
        ref = quote(self._head_sha, safe="")
        payload = self._get(
            f"/repos/{self._repo}/contents/{encoded_path}?ref={ref}",
            not_found_exc=KeyError,
        )
        return parse_file_content(payload)
