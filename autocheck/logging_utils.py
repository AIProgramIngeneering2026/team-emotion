"""Структурированное JSON-логирование и correlation ID (пункты 7.1 и 7.2).

Все события пишутся одной JSON-строкой в логгер ``autocheck.events``.
Секреты (токены, заголовки Authorization, пароли) и содержимое пользовательских
документов (``files``, ``base``) автоматически исключаются до записи в журнал.
"""
from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import re
from typing import Any
import uuid

LOGGER_NAME = "autocheck.events"

_correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)

_SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "token",
        "access_token",
        "api_key",
        "x-api-key",
        "secret",
        "password",
        "cookie",
        "set-cookie",
        "files",
        "base",
        "content",
    }
)

_SECRET_VALUE_RE = re.compile(
    r"(?i)(bearer\s+\S+|gh[pousr]_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]+)"
)


def new_correlation_id() -> str:
    return str(uuid.uuid4())


def get_correlation_id() -> str | None:
    return _correlation_id_var.get()


def set_correlation_id(value: str | None):
    return _correlation_id_var.set(value)


def reset_correlation_id(token) -> None:
    _correlation_id_var.reset(token)


def sanitize_value(key: str, value: Any) -> Any:
    """Убирает секреты и пользовательские документы из полей события."""
    if key.lower() in _SENSITIVE_KEYS:
        return "[REDACTED]"
    if isinstance(value, str):
        return _SECRET_VALUE_RE.sub("[REDACTED]", value)
    if isinstance(value, dict):
        return {k: sanitize_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_value(key, v) for v in value]
    return value


class JsonEventFormatter(logging.Formatter):
    """Форматирует LogRecord в одну JSON-строку с временем и уровнем."""

    def format(self, record: logging.LogRecord) -> str:
        payload = getattr(record, "event_payload", None)
        if isinstance(payload, dict):
            data = dict(payload)
        else:
            data = {"event": "log", "message": sanitize_value("message", record.getMessage())}
        data.setdefault("time", datetime.now(timezone.utc).isoformat())
        data.setdefault("level", record.levelname)
        return json.dumps(data, ensure_ascii=False, sort_keys=True)


def configure_logging() -> logging.Logger:
    """Настраивает логгер ``autocheck.events`` с JSON-форматтером (идемпотентно)."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.disabled = False
    logger.setLevel(logging.INFO)
    if not any(isinstance(h.formatter, JsonEventFormatter) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonEventFormatter())
        logger.addHandler(handler)
    return logger


def emit_event(
    event: str,
    *,
    level: int = logging.INFO,
    correlation_id: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """Записывает структурированное JSON-событие и возвращает его словарь."""
    logger = configure_logging()
    cid = correlation_id if correlation_id is not None else get_correlation_id()
    payload: dict[str, Any] = {
        "time": datetime.now(timezone.utc).isoformat(),
        "level": logging.getLevelName(level),
        "event": event,
    }
    if cid is not None:
        payload["correlation_id"] = cid
    for key, val in fields.items():
        if val is not None:
            payload[key] = sanitize_value(key, val)
    logger.log(level, json.dumps(payload, ensure_ascii=False, sort_keys=True), extra={"event_payload": payload})
    return payload
