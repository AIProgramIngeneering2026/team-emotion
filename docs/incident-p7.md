# Разбор отказа внешней зависимости по журналу (пункт 7.6)

## 1. Как воспроизвести

Отказ воспроизводится детерминированным интеграционным тестом с локальным fake-сервером GitHub API (`tests/fake_github.py` из практики 6), в котором задержка ответа внешнего сервера (`delay_s = 0.4s`) превышает таймаут адаптера (`timeout = 0.1s`):

```bash
pytest tests/test_p7_incident.py -v
```

Шаги сценария:
1. Поднимается локальный `FakeGitHubServer` с задержкой ответа `0.4s`.
2. Клиент отправляет `POST /checks` с заголовком `X-Correlation-ID: inc-p7-req-001` и `Idempotency-Key: inc-p7-idem-001` (передаётся искусственный токен в `Authorization` для проверки, что секрет не утекает в журнал).
3. `GitHubAdapter` обращается к `GET /repos/AIProgramIngeneering2026/Zadania/pulls/76/files`, получает `httpx.ReadTimeout` по истечении `0.1s` и переводит ошибку в `SourceUnavailable`.
4. `Dispatcher` завершает Проверку (Job) в предусмотренном финальном состоянии `error` с кодом `github_unavailable` и сохраняет итог в БД.
5. Следующим запросом `GET /checks/{job_id}` с новым `X-Correlation-ID: inc-p7-status-002` клиент проверяет итоговое состояние Job.

## 2. Безопасный фрагмент журнала одного инцидента

Ниже приведены структурированные JSON-события из логгера `autocheck.events` (секреты и содержимое документов отсутствуют):

```json
{"correlation_id": "inc-p7-req-001", "event": "http_request_started", "level": "INFO", "operation": "POST /checks", "time": "2026-12-20T16:55:01.102000+00:00"}
{"checks": ["structure"], "correlation_id": "inc-p7-req-001", "creation_correlation_id": "inc-p7-req-001", "event": "job_started", "job_id": "<job_id>", "level": "INFO", "operation": "run_check", "pr_number": 76, "repo": "AIProgramIngeneering2026/Zadania", "time": "2026-12-20T16:55:01.114000+00:00"}
{"correlation_id": "inc-p7-req-001", "creation_correlation_id": "inc-p7-req-001", "error_code": "github_unavailable", "event": "job_finished", "job_id": "<job_id>", "level": "ERROR", "operation": "run_check", "outcome": "error", "time": "2026-12-20T16:55:01.221000+00:00"}
{"correlation_id": "inc-p7-req-001", "event": "http_request_finished", "level": "INFO", "operation": "POST /checks", "status_code": 201, "time": "2026-12-20T16:55:01.225000+00:00"}
{"correlation_id": "inc-p7-status-002", "event": "http_request_started", "level": "INFO", "operation": "GET /checks/<job_id>", "time": "2026-12-20T16:55:01.230000+00:00"}
{"correlation_id": "inc-p7-status-002", "event": "job_status_queried", "job_id": "<job_id>", "level": "INFO", "operation": "get_check", "outcome": "error", "time": "2026-12-20T16:55:01.234000+00:00"}
{"correlation_id": "inc-p7-status-002", "event": "http_request_finished", "level": "INFO", "operation": "GET /checks/<job_id>", "status_code": 200, "time": "2026-12-20T16:55:01.235000+00:00"}
```

**Исход Job:** `status = "error"`, `error_reason = "github_unavailable"`. Запрос создания (`inc-p7-req-001`), выполнение Job (`creation_correlation_id = inc-p7-req-001`, `job_id = <job_id>`) и последующий запрос состояния (`inc-p7-status-002`, тот же `job_id`) однозначно связываются.

## 3. Факты, гипотезы и границы выводов по журналу

### Факты (точно подтверждены журналом)
- Запрос `POST /checks` с `correlation_id = inc-p7-req-001` принят и создал Job `<job_id>` для `AIProgramIngeneering2026/Zadania` PR #76.
- Выполнение `run_check` стартовало в `16:55:01.114Z` и завершилось через ~107 мс (`16:55:01.221Z`) с уровнем `ERROR`, исходом `outcome = "error"` и кодом `error_code = "github_unavailable"`.
- HTTP-ответ на `POST /checks` вернул `201` (Job создана и сохранена в финальном состоянии `error`), а повторный запрос `GET /checks/<job_id>` с отдельным `correlation_id = inc-p7-status-002` подтвердил сохранённый статус `error`.
- Секретный токен (`Authorization`) и содержимое пользовательских файлов в журнале отсутствуют.

### Гипотезы (возможные причины, НЕ доказанные одним только логом)
1. Внешний GitHub API деградировал и отвечает дольше установленного таймаута адаптера.
2. Потеря пакетов / сетевая задержка на участке между контейнером `app` и внешним API.
3. Выбран слишком агрессивный таймаут на стороне `GitHubAdapter` для крупного PR.

### Чего нельзя установить по журналу и какие данные нужны для проверки
- **Таймаут сам по себе не доказывает, что запрос не дошёл до внешней стороны и что внешний эффект не произошёл** (в случае write-операции, например публикации комментария в PR, внешний сервис мог принять и выполнить запрос уже после того, как клиент закрыл соединение по таймауту).
- По логу нашего сервиса не видно, на каком именно участке произошла задержка (DNS, TCP-рукопожатие, обработка на стороне GitHub, потеря ответа в сети).
- **Какие данные нужны для проверки гипотезы:**
  - Логи и метрики задержки (p95/p99) на стороне внешнего провайдера / прокси (или `FakeGitHubServer.request_count` / access-log);
  - Статус-страница / аудит-лог GitHub API по времени инцидента и идентификатору запроса (`X-GitHub-Request-Id`);
  - При write-операциях — сверка фактического состояния ресурса на внешней стороне (или повтор с идемпотентным ключом).
