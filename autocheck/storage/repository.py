"""SqlCheckRepository — хранилище Проверок на SQLAlchemy.

Тот же интерфейс, что InMemoryCheckRepository из практики 3 (add / get / next_queued),
плюс сохранение результатов и идемпотентности. Главное требование практики 4:
смена состояния Проверки и запись её результатов — в ОДНОЙ транзакции (обе или ни одной).
"""
from __future__ import annotations

from datetime import datetime, timezone
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from autocheck.core.advisor import AdvisorProposal, EvidenceItem, OperatorDecision, StoredAdvisory
from autocheck.core.check import Check, Status
from autocheck.core.tool import Problem, ToolResult

from .models import AdvisoryDecisionRow, AdvisoryRow, CheckResultRow, CheckRow, IdempotencyRow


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

    # --- предложения агента и решения операторов (практика 8) ---

    @staticmethod
    def _row_to_advisory(row: AdvisoryRow) -> StoredAdvisory:
        return StoredAdvisory(
            id=row.id,
            check_id=row.check_id,
            status=row.status,
            action=row.action,
            reason=row.reason,
            evidence=tuple(EvidenceItem(e["field"], e["value"]) for e in (row.evidence or [])),
            confidence=row.confidence,
            created_at=row.created_at,
        )

    @staticmethod
    def _row_to_decision(row: AdvisoryDecisionRow) -> OperatorDecision:
        return OperatorDecision(
            advisory_id=row.advisory_id,
            check_id=row.check_id,
            decision=row.decision,
            comment=row.comment,
            decided_at=row.decided_at,
        )

    def get_advisory_by_check(self, check_id: str) -> StoredAdvisory | None:
        row = self._s.scalars(select(AdvisoryRow).where(AdvisoryRow.check_id == check_id)).first()
        return self._row_to_advisory(row) if row else None

    def save_advisory_or_get_existing(
        self, check_id: str, proposal: AdvisorProposal
    ) -> tuple[StoredAdvisory, bool]:
        """Атомарно сохраняет одно предложение для check_id; при гонке возвращает победившее."""
        row = AdvisoryRow(
            id=str(uuid.uuid4()),
            check_id=check_id,
            status="pending_decision",
            action=proposal.action,
            reason=proposal.reason,
            evidence=[e.to_dict() for e in proposal.evidence],
            confidence=proposal.confidence,
            created_at=datetime.now(timezone.utc),
        )
        try:
            self._s.add(row)
            self._s.commit()
            return self._row_to_advisory(row), True
        except IntegrityError:
            self._s.rollback()
            existing = self.get_advisory_by_check(check_id)
            if existing is None:  # pragma: no cover
                raise
            return existing, False

    def get_decision_by_advisory(self, advisory_id: str) -> OperatorDecision | None:
        row = self._s.scalars(
            select(AdvisoryDecisionRow).where(AdvisoryDecisionRow.advisory_id == advisory_id)
        ).first()
        return self._row_to_decision(row) if row else None

    def save_decision_or_get_existing(
        self,
        advisory_id: str,
        check_id: str,
        decision: str,
        comment: str,
    ) -> tuple[OperatorDecision, bool]:
        """Сохраняет первое решение оператора и переводит предложение в decided; при гонке возвращает существующее."""
        dec_row = AdvisoryDecisionRow(
            advisory_id=advisory_id,
            check_id=check_id,
            decision=decision,
            comment=comment,
            decided_at=datetime.now(timezone.utc),
        )
        try:
            self._s.add(dec_row)
            adv_row = self._s.get(AdvisoryRow, advisory_id)
            if adv_row is not None:
                adv_row.status = "decided"
            self._s.commit()
            return self._row_to_decision(dec_row), True
        except IntegrityError:
            self._s.rollback()
            existing = self.get_decision_by_advisory(advisory_id)
            if existing is None:  # pragma: no cover
                raise
            return existing, False
