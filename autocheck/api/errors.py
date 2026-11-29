"""Единый формат ошибок. Одно тело у всех ошибок: код, сообщение, детали.

Статус — по смыслу: ошибка клиента — 4xx, сбой сервиса — 5xx.
В ответе нет трасс, путей к файлам и SQL: наружу уходит только code/message/details.
"""
from __future__ import annotations

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from autocheck.core.errors import CoreError, InvalidTransition, UnknownCheck, ValidationError

# код ошибки ядра -> HTTP-статус
_CORE_STATUS = {
    ValidationError.code: 400,
    UnknownCheck.code: 400,
    InvalidTransition.code: 409,
}


class ApiError(Exception):
    """Ошибки уровня API (не ядра): not_found, idempotency_conflict и т. п."""

    def __init__(self, status: int, code: str, message: str, **details):
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def _body(code: str, message: str, details: dict) -> dict:
    return {"error": {"code": code, "message": message, "details": details}}


def register(app) -> None:
    @app.exception_handler(CoreError)
    async def _core(_: Request, exc: CoreError):
        status = _CORE_STATUS.get(exc.code, 400)
        return JSONResponse(status_code=status, content=_body(exc.code, exc.message, exc.details))

    @app.exception_handler(ApiError)
    async def _api(_: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status, content=_body(exc.code, exc.message, exc.details))

    @app.exception_handler(RequestValidationError)
    async def _req(_: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        field = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        return JSONResponse(
            status_code=400,
            content=_body("validation_error", "Неверное тело запроса", {"field": field} if field else {}),
        )

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception):
        # сбой сервиса: наружу только общий код, без трассы и внутренних деталей
        return JSONResponse(status_code=500, content=_body("internal_error", "Внутренняя ошибка сервиса", {}))
