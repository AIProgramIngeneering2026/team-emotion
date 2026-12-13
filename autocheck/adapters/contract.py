"""Проверка HTTP-контракта и структуры тела ответа GitHub REST API (пункты 6.2 и 6.3)."""
from __future__ import annotations

import base64
import binascii
from typing import Any

import httpx

from autocheck.core.tool import (
    BadSourceResponse,
    FileTooLarge,
    PRFile,
    PullRequestNotFound,
    PullRequestTooLarge,
    SourceUnavailable,
)

EXPECTED_CONTENT_TYPE = "application/json"
REQUIRED_MEDIA_HEADER = "X-GitHub-Media-Type"
ALLOWED_FILE_STATUSES = frozenset({"added", "modified", "removed", "renamed"})


def _media_type(content_type: str | None) -> str:
    if not content_type:
        return ""
    return content_type.split(";", 1)[0].strip().lower()


def validate_http_response(
    response: httpx.Response,
    *,
    not_found_exc: type[Exception] = PullRequestNotFound,
) -> Any:
    """Проверить HTTP-статус, обязательные заголовки и разобрать JSON-тело.

    Даже если тело ответа читается как валидный JSON, нарушение HTTP-контракта
    (статус, Content-Type или отсутствие X-GitHub-Media-Type) приводит к BadSourceResponse.
    """
    status = response.status_code
    if status == 404:
        raise not_found_exc("ресурс не найден в GitHub API")
    if status == 429 or 500 <= status < 600:
        raise SourceUnavailable(f"временная ошибка GitHub API: HTTP {status}")
    if status != 200:
        raise BadSourceResponse(f"неожиданный HTTP-статус GitHub API: {status}")

    content_type = _media_type(response.headers.get("content-type"))
    if content_type != EXPECTED_CONTENT_TYPE:
        raise BadSourceResponse(
            f"неверный Content-Type: ожидался {EXPECTED_CONTENT_TYPE}, получен {content_type!r}"
        )

    if not response.headers.get(REQUIRED_MEDIA_HEADER):
        raise BadSourceResponse(f"отсутствует обязательный заголовок {REQUIRED_MEDIA_HEADER}")

    try:
        return response.json()
    except ValueError as exc:
        raise BadSourceResponse("тело ответа не является валидным JSON") from exc


def parse_pr_files(payload: Any, *, max_files: int = 300) -> list[PRFile]:
    """Проверить структуру списка файлов PR и преобразовать в list[PRFile]."""
    if not isinstance(payload, list):
        raise BadSourceResponse("ожидался JSON-массив файлов PR")
    if len(payload) > max_files:
        raise PullRequestTooLarge(f"слишком много файлов в PR: {len(payload)} > {max_files}")

    files: list[PRFile] = []
    for item in payload:
        if not isinstance(item, dict):
            raise BadSourceResponse("элемент списка файлов PR должен быть объектом")
        filename = item.get("filename")
        status = item.get("status", "added")
        if not isinstance(filename, str) or not filename.strip():
            raise BadSourceResponse("в элементе списка файлов отсутствует непустое поле filename")
        if status not in ALLOWED_FILE_STATUSES:
            raise BadSourceResponse(f"недопустимый статус файла PR: {status!r}")
        files.append(PRFile(path=filename, status=status))
    return files


def parse_file_content(payload: Any, *, max_bytes: int = 1_048_576) -> str:
    """Проверить структуру ответа /contents/{path} и декодировать содержимое файла."""
    if not isinstance(payload, dict):
        raise BadSourceResponse("ожидался JSON-объект содержимого файла")

    size = payload.get("size")
    if isinstance(size, int) and size > max_bytes:
        raise FileTooLarge(f"файл превышает лимит {max_bytes} байт")

    encoding = payload.get("encoding")
    raw_content = payload.get("content")
    if encoding != "base64" or not isinstance(raw_content, str):
        raise BadSourceResponse("ожидалось base64-содержимое файла в поле content")

    try:
        decoded = base64.b64decode(raw_content, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise BadSourceResponse("некорректное base64-содержимое файла") from exc

    if len(decoded) > max_bytes:
        raise FileTooLarge(f"файл превышает лимит {max_bytes} байт")

    try:
        return decoded.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BadSourceResponse("содержимое файла не является валидным UTF-8") from exc
