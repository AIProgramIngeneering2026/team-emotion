"""Подключение к БД. По умолчанию SQLite-файл, в тестах — отдельный файл или :memory:.

Таблицы здесь НЕ создаются: схему накатывают миграции (alembic upgrade head).
Это требование практики 4 — никакого create_all при старте сервиса.
"""
from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def database_url() -> str:
    return os.environ.get("AUTOCHECK_DB_URL", "sqlite:///autocheck.db")


def make_engine(url: str | None = None):
    url = url or database_url()
    # check_same_thread=False — FastAPI может работать из нескольких потоков
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=connect_args, future=True)
    return engine


_engine = None
SessionLocal = sessionmaker(autoflush=False, autocommit=False, future=True)


def get_engine():
    global _engine
    if _engine is None:
        _engine = make_engine()
        SessionLocal.configure(bind=_engine)
    return _engine


def session_scope():
    """Фабрика сессий для зависимости FastAPI."""
    get_engine()
    return SessionLocal()
