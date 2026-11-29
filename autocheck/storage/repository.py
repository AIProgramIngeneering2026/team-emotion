"""SqlCheckRepository — хранилище Проверок на SQLAlchemy.

Тот же интерфейс, что InMemoryCheckRepository из практики 3 (add / get / next_queued),
плюс сохранение результатов и идемпотентности. Главное требование практики 4:
смена состояния Проверки и запись её результатов — в ОДНОЙ транзакции (обе или ни одной).
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from autocheck.core.check import Check, Status
from autocheck.core.tool import Problem, ToolResult

from .models import CheckResultRow, CheckRow, IdempotencyRow


def _row_to_check(row: CheckRow) -> Check:
    check = Check(
        repo=row.repo,
        pr_number=row.pr_number,
        checks=tuple(row.checks),
        params=dict(row.params or {}),
        id=row.id,
    )
    check.status = Status(row.status)
    check.head_sha = row.head_sha
    check.error_reason = row.error_reason
    check.started_at = row.started_at
    check.results = {
        r.name: ToolResult(
            status=r.status,
            problems=tuple(Problem(p.get("message", ""), p.get("path")) for p in (r.problems or [])),
            error_reason=r.error_reason,
        )
        for r in row.results
    }
    return check


class SqlCheckRepository:
    def __init__(self, session: Session) -> None:
        self._s = session

    def add(self, check: Check) -> None:
        """Сохранить только что созданную Проверку (состояние queued), атомарно."""
        row = CheckRow(
            id=check.id,
            repo=check.repo,
            pr_number=check.pr_number,
            checks=list(check.checks),
            params=check.params,
            status=check.status.value,
            head_sha=check.head_sha,
            error_reason=check.error_reason,
            started_at=check.started_at,
        )
        self._s.add(row)
        self._s.commit()

    def get(self, check_id: str) -> Check | None:
        row = self._s.get(CheckRow, check_id)
        return _row_to_check(row) if row else None

    def next_queued(self) -> Check | None:
        row = self._s.scalars(select(CheckRow).where(CheckRow.status == Status.QUEUED.value)).first()
        return _row_to_check(row) if row else None

    def save_run(self, check: Check) -> None:
        """Записать итог прогона: новое состояние Проверки И все её результаты — в одной транзакции.
        Если что-то падает на середине, транзакция откатывается целиком: не будет Проверки
        в состоянии passed без сохранённых результатов, и наоборот."""
        row = self._s.get(CheckRow, check.id)
        if row is None:
            raise KeyError(check.id)
        try:
            row.status = check.status.value
            row.head_sha = check.head_sha
            row.error_reason = check.error_reason
            row.started_at = check.started_at
            # результаты пишем заново, старые в рамках этой же транзакции убираем
            row.results.clear()
            self._s.flush()
            for name, result in check.results.items():
                row.results.append(
                    CheckResultRow(
                        name=name,
                        status=result.status,
                        error_reason=result.error_reason,
                        problems=[{"message": p.message, "path": p.path} for p in result.problems],
                    )
                )
            self._s.commit()
        except Exception:
            self._s.rollback()
            raise

    # --- идемпотентность: ключи хранятся в БД, а не в памяти процесса ---

    def find_idempotent(self, key: str) -> IdempotencyRow | None:
        return self._s.get(IdempotencyRow, key)

    def save_idempotent(self, key: str, request_hash: str, check_id: str) -> None:
        self._s.add(IdempotencyRow(key=key, request_hash=request_hash, check_id=check_id))
        self._s.commit()
