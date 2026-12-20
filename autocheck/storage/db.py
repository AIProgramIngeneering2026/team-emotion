"""Подключение к БД: PostgreSQL в продакшене/Docker Compose, SQLite в юнит-тестах.

Таблицы здесь НЕ создаются: схему накатывают миграции (alembic upgrade head).
pool_pre_ping=True гарантирует восстановление соединений после перезапуска БД
без перезапуска приложения (пункты 7.3 и 7.4).
"""
from __future__ import annotations

import os

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def database_url() -> str:
    return os.environ.get("AUTOCHECK_DB_URL", "sqlite:///autocheck.db")


def make_engine(url: str | None = None):
    url = url or database_url()
    if url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
    else:
        connect_args = {"connect_timeout": 2}
    engine = create_engine(
        url,
        connect_args=connect_args,
        pool_pre_ping=True,
        future=True,
    )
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


def check_db_connection() -> bool:
    """Лёгкая проверка доступности БД (SELECT 1) для readiness-пробы."""
    try:
        engine = get_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
