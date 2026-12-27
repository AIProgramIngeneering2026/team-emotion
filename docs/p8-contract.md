# Контракт предложения агента и API оператора (пункт 8.2)

## 1. Вход Tool (`AdvisorContext`)

Вход формируется кодом (`build_advisor_context(check)`) строго по белому списку полей сохранённой Проверки (`Check`). Секреты, токены и содержимое пользовательских документов не передаются.

```json
{
  "job_id": "11111111-2222-3333-4444-555555555555",
  "repo": "AIProgramIngeneering2026/Zadania",
  "pr_number": 76,
  "status": "error",
  "error_reason": "github_unavailable",
  "checks": ["structure"],
  "result_statuses": {"structure": "error"},
  "problem_count": 0
}
```

## 2. Выход Tool (`AdvisorProposal`)

Закрытый перечень допустимых рекомендаций (`ALLOWED_ACTIONS`):
- `approve_and_merge`
- `request_student_fixes`
- `check_github_status`
- `escalate_to_instructor`
- `manual_review`

Правила валидации ответа (`validate_proposal`):
- Допускаются **только** поля `action`, `reason`, `evidence`, `confidence`. Любые лишние поля (включая `decision`, `auto_approve`, `operator_decision`, `status`) немедленно отклоняются.
- `action` ∈ `ALLOWED_ACTIONS`.
- `reason` — непустая строка.
- `confidence` — число (`int`/`float`, но не `bool`) в диапазоне `[0.0, 1.0]`.
- `evidence` — непустой список объектов `{"field": "<имя поля из AdvisorContext>", "value": <точное значение из контекста>}`. Каждый факт проверяется на совпадение с переданным контекстом.

Пример корректного ответа mock-агента:

```json
{
  "action": "check_github_status",
  "reason": "Внешний GitHub API не ответил в пределах таймаута. Перед повтором стоит сверить доступность провайдера.",
  "evidence": [
    {"field": "status", "value": "error"},
    {"field": "error_reason", "value": "github_unavailable"}
  ],
  "confidence": 0.85
}
```

## 3. Операции HTTP API

Решение оператора и его обоснование хранятся в отдельной таблице (`advisory_decisions`), отдельно от ответа агента (`advisories`).

### `POST /checks/{check_id}/advisory` — запросить анализ завершённой Job
- Обычный `GET /checks/{check_id}` анализ **не запускает**.
- Если Job не найдена → `404 not_found`; если не в финальном состоянии → `409 job_not_finished` (до вызова агента).
- При первом успешном анализе возвращает `201` с предложением в статусе `pending_decision` (`decision: null`).
- При повторном или одновременном запросе для той же Job возвращает `200` с тем же `advisory_id` и тем же предложением.
- При таймауте агента → `504 advisor_timeout`; при нарушении контракта ответа → `502 invalid_advisor_response` (ничего не сохраняется).

### `GET /checks/{check_id}/advisory` — прочитать предложение и решение
- Возвращает `200` с объектом `{"advisory": {...}, "decision": {...} | null}`.
- Если предложение ещё не создано → `404 advisory_not_found`.

### `POST /checks/{check_id}/advisory/decision` — записать решение оператора
Тело запроса:

```json
{
  "advisory_id": "a1b2c3d4-...",
  "decision": "accept",
  "comment": "Сверю доступность GitHub API и статус PR вручную"
}
```

- `decision`: `"accept"` или `"reject"`; `comment`: обязательная непустая строка.
- Сервер фиксирует серверное время `decided_at` (UTC) и переводит статус предложения в `decided`.
- Принятие фиксирует только согласие оператора: сервис **не** выполняет предложенное действие, **не** перезапускает Job и **не** меняет исход Job.
- Повтор с теми же `advisory_id`, `decision`, `comment` возвращает `200` с сохранёнными данными и исходным `decided_at`.
- Попытка изменить выбор или комментарий после записи → `409 decision_conflict`.
