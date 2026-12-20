"""FastAPI-приложение AutoCheck. Тонкий HTTP-слой над ядром практики 3.

Эндпойнты по контракту из docs/api/openapi.yaml:
  POST /checks            — поставить Проверку (идемпотентно по заголовку Idempotency-Key)
  GET  /checks/{id}       — состояние и результаты
  GET  /checks/{id}/result — только результаты
  POST /checks/{id}/cancel — отмена
"""
from __future__ import annotations

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse

from autocheck.logging_utils import (
    configure_logging,
    emit_event,
    new_correlation_id,
    reset_correlation_id,
    set_correlation_id,
)

from autocheck.storage.db import check_db_connection

from . import errors
from .deps import get_service, get_session
from .schemas import CheckCreate, CheckOut, ErrorOut, ResultOut

configure_logging()

app = FastAPI(
    title="AutoCheck API",
    version="0.7.0",
    description="Сервис автопроверки учебных работ. Единый формат ошибок: code, message, details.",
)
errors.register(app)


@app.middleware("http")
async def correlation_middleware(request: Request, call_next):
    cid = request.headers.get("X-Correlation-ID") or new_correlation_id()
    token = set_correlation_id(cid)
    emit_event(
        "http_request_started",
        correlation_id=cid,
        operation=f"{request.method} {request.url.path}",
    )
    try:
        response = await call_next(request)
    finally:
        reset_correlation_id(token)
    response.headers["X-Correlation-ID"] = cid
    emit_event(
        "http_request_finished",
        correlation_id=cid,
        operation=f"{request.method} {request.url.path}",
        status_code=response.status_code,
    )
    return response


def _to_out(check) -> CheckOut:
    return CheckOut(
        id=check.id,
        repo=check.repo,
        pr_number=check.pr_number,
        checks=list(check.checks),
        status=check.status.value,
        head_sha=check.head_sha,
        error_reason=check.error_reason,
        results={
            name: ResultOut(
                status=r.status,
                problems=[{"message": p.message, "path": p.path} for p in r.problems],
                error_reason=r.error_reason,
            )
            for name, r in check.results.items()
        },
    )


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/health/live")
def liveness() -> dict:
    """Liveness-проба (пункт 7.3): процесс жив, не зависит от доступности БД."""
    return {"status": "alive"}


@app.get("/health/ready")
def readiness():
    """Readiness-проба (пункт 7.3): 200 если БД доступна, 503 если БД недоступна."""
    if check_db_connection():
        return {"status": "ready", "db": "ok"}
    return JSONResponse(status_code=503, content={"status": "not_ready", "db": "unavailable"})


@app.post(
    "/checks",
    response_model=CheckOut,
    responses={400: {"model": ErrorOut}, 409: {"model": ErrorOut}},
)
def create_check(
    body: CheckCreate,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session=Depends(get_session),
):
    service = get_service(session)
    check, created = service.create(body, idempotency_key)
    response.status_code = 201 if created else 200
    return _to_out(check)


@app.get("/checks/{check_id}", response_model=CheckOut, responses={404: {"model": ErrorOut}})
def get_check(check_id: str, session=Depends(get_session)):
    return _to_out(get_service(session).get(check_id))


@app.get("/checks/{check_id}/result", responses={404: {"model": ErrorOut}})
def get_result(check_id: str, session=Depends(get_session)):
    check = get_service(session).get(check_id)
    return JSONResponse(
        {
            "id": check.id,
            "status": check.status.value,
            "results": {
                name: {
                    "status": r.status,
                    "problems": [{"message": p.message, "path": p.path} for p in r.problems],
                    "error_reason": r.error_reason,
                }
                for name, r in check.results.items()
            },
        }
    )


@app.post("/checks/{check_id}/cancel", response_model=CheckOut, responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}})
def cancel_check(check_id: str, session=Depends(get_session)):
    return _to_out(get_service(session).cancel(check_id))
