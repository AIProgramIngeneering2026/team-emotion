"""Сборка зависимостей: реестр Tool и сессия БД на каждый запрос."""
from __future__ import annotations

from collections.abc import Iterator

from autocheck.core.registry import Registry
from autocheck.storage.db import session_scope
from autocheck.storage.repository import SqlCheckRepository
from autocheck.tools.sections import SectionsTool
from autocheck.tools.structure import StructureTool

from .service import CheckService


def build_registry() -> Registry:
    registry = Registry()
    registry.register(StructureTool())
    registry.register(SectionsTool())
    return registry


_REGISTRY = build_registry()


def get_session() -> Iterator:
    session = session_scope()
    try:
        yield session
    finally:
        session.close()


def get_service(session) -> CheckService:
    return CheckService(SqlCheckRepository(session), _REGISTRY)
