"""Перенос данных (checks, check_results, idempotency_keys) из SQLite в PostgreSQL (пункт 7.4).

Использование:
    python scripts/migrate_sqlite_to_pg.py \
        --source sqlite:///autocheck.db \
        --target postgresql+psycopg://autocheck:autocheck_dev@localhost:5432/autocheck

Скрипт идемпотентен: записи, уже существующие в целевой БД, пропускаются.
Перед переносом на целевой БД должны быть применены миграции (`alembic upgrade head`).
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from autocheck.storage.db import make_engine
from autocheck.storage.models import CheckResultRow, CheckRow, IdempotencyRow


@dataclass
class MigrationStats:
    checks: int = 0
    results: int = 0
    idempotency_keys: int = 0


def migrate_data(source_url: str, target_url: str) -> MigrationStats:
    src_engine = make_engine(source_url)
    dst_engine = make_engine(target_url)
    stats = MigrationStats()

    try:
        with Session(src_engine) as src, Session(dst_engine) as dst:
            for row in src.scalars(select(CheckRow)).all():
                if dst.get(CheckRow, row.id) is not None:
                    continue
                new_check = CheckRow(
                    id=row.id,
                    repo=row.repo,
                    pr_number=row.pr_number,
                    checks=list(row.checks),
                    params=dict(row.params or {}),
                    status=row.status,
                    head_sha=row.head_sha,
                    error_reason=row.error_reason,
                    started_at=row.started_at,
                    created_at=row.created_at,
                )
                for res in row.results:
                    new_check.results.append(
                        CheckResultRow(
                            name=res.name,
                            status=res.status,
                            error_reason=res.error_reason,
                            problems=list(res.problems or []),
                        )
                    )
                    stats.results += 1
                dst.add(new_check)
                stats.checks += 1

            for idem in src.scalars(select(IdempotencyRow)).all():
                if dst.get(IdempotencyRow, idem.key) is not None:
                    continue
                dst.add(
                    IdempotencyRow(
                        key=idem.key,
                        request_hash=idem.request_hash,
                        check_id=idem.check_id,
                        created_at=idem.created_at,
                    )
                )
                stats.idempotency_keys += 1

            dst.commit()
    finally:
        src_engine.dispose()
        dst_engine.dispose()

    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Перенос данных AutoCheck из SQLite в PostgreSQL")
    parser.add_argument("--source", required=True, help="URL исходной БД (например, sqlite:///autocheck.db)")
    parser.add_argument("--target", required=True, help="URL целевой БД (PostgreSQL)")
    args = parser.parse_args(argv)
    stats = migrate_data(args.source, args.target)
    print(
        f"Перенесено: checks={stats.checks}, "
        f"results={stats.results}, idempotency_keys={stats.idempotency_keys}"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
