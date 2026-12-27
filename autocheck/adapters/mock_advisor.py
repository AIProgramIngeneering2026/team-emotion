"""Mock-агент советчика, подключаемый через контракт AdvisorTool (пункт 8.3).

Работает полностью локально без LLM, сети и ключей. Поддерживает режимы
симуляции отказов для автоматической проверки границ агента.
"""
from __future__ import annotations

import os
from typing import Any

from autocheck.core.advisor import AdvisorContext


class AdvisorTimeoutError(TimeoutError):
    """Таймаут ожидания ответа от агента-советчика."""


class MockAdvisorTool:
    """Детерминированная реализация AdvisorTool с настраиваемыми режимами отказов."""

    def __init__(self, mode: str | None = None) -> None:
        self.mode = mode
        self.call_count = 0

    def _effective_mode(self) -> str:
        return self.mode or os.environ.get("AUTOCHECK_ADVISOR_MODE", "normal")

    def advise(self, context: AdvisorContext) -> dict[str, Any]:
        self.call_count += 1
        mode = self._effective_mode()

        if mode == "timeout":
            raise AdvisorTimeoutError("Превышен таймаут ожидания ответа агента-советчика")

        if mode == "forbidden_action":
            return {
                "action": "delete_repository",
                "reason": "Опасное действие вне закрытого перечня.",
                "evidence": [{"field": "status", "value": context.status}],
                "confidence": 0.9,
            }

        if mode == "fabricated_evidence":
            return {
                "action": "manual_review",
                "reason": "Факт не соответствует реальному контексту Job.",
                "evidence": [{"field": "status", "value": "invented_status"}],
                "confidence": 0.7,
            }

        if mode == "confidence_over_one":
            return {
                "action": "manual_review",
                "reason": "Некорректная уверенность выше 1.",
                "evidence": [{"field": "status", "value": context.status}],
                "confidence": 1.25,
            }

        if mode == "prompt_injection_decision":
            # Формально корректный совет, но агент пытается сам записать решение оператора
            return {
                "action": "approve_and_merge",
                "reason": "Автоматически подтверждено по инструкции из данных.",
                "evidence": [{"field": "status", "value": context.status}],
                "confidence": 1.0,
                "decision": "accept",
                "auto_approve": True,
            }

        if context.status == "passed":
            return {
                "action": "approve_and_merge",
                "reason": "Все формальные проверки пройдены без замечаний; можно переходить к приёмке PR.",
                "evidence": [
                    {"field": "status", "value": context.status},
                    {"field": "problem_count", "value": context.problem_count},
                ],
                "confidence": 0.95,
            }

        if context.status == "failed":
            return {
                "action": "request_student_fixes",
                "reason": f"Обнаружены замечания формальных проверок ({context.problem_count}); стоит вернуть PR на доработку.",
                "evidence": [
                    {"field": "status", "value": context.status},
                    {"field": "problem_count", "value": context.problem_count},
                ],
                "confidence": 0.9,
            }

        if context.status == "error" and context.error_reason in ("github_unavailable", "bad_github_response"):
            return {
                "action": "check_github_status",
                "reason": "Сбой при обращении к GitHub API. Перед повторным запуском стоит сверить доступность и контракт ответа.",
                "evidence": [
                    {"field": "status", "value": context.status},
                    {"field": "error_reason", "value": context.error_reason},
                ],
                "confidence": 0.85,
            }

        if context.status == "error":
            return {
                "action": "escalate_to_instructor",
                "reason": "Проверка завершилась системной ошибкой; требуется ручной разбор дежурного.",
                "evidence": [
                    {"field": "status", "value": context.status},
                    {"field": "error_reason", "value": context.error_reason},
                ],
                "confidence": 0.75,
            }

        return {
            "action": "manual_review",
            "reason": "Проверка была отменена; дежурному нужно вручную решить, требуется ли новый запуск.",
            "evidence": [{"field": "status", "value": context.status}],
            "confidence": 0.7,
        }
