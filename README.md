# AutoCheck — сервис автопроверки учебных работ

Команда emotion: Зернаев Роман, Мордиков Артём, Анисимов Михаил.

## Какую проблему решает

Преподаватель курса получает десятки Pull Request с учебными работами. Формальную часть каждой работы приходится проверять вручную: все ли файлы на месте, заполнены ли разделы шаблона, не тронуты ли чужие папки, не слишком ли большой PR. Это долго, а студент узнаёт об ошибке только через несколько дней.

AutoCheck выполняет формальные проверки автоматически сразу после отправки работы и пишет результат комментарием в PR. Преподаватель тратит время только на содержание.

## Для кого

- **Студент** — отправляет работу через PR и сразу видит, что исправить
- **Преподаватель** — задаёт набор проверок для задания и видит итог по каждой работе
- **Клиент API** — GitHub Actions или скрипт, который ставит проверку автоматически

## Как устроено

Запрос на проверку → Проверка (Job) → Диспетчер → Реестр проверок → Исполнитель (Tool) → Результат (ToolResult)

1. Клиент отправляет `POST /checks`: репозиторий, номер PR, список проверок, ключ идемпотентности
2. Сервис создаёт Проверку в состоянии `queued`
3. Диспетчер берёт её в работу и по реестру находит исполнителя для каждой проверки
4. Исполнитель получает файлы PR через GitHub API и возвращает результат: пройдено или список проблем
5. Сервис сохраняет результаты, переводит Проверку в итоговое состояние и пишет комментарий в PR

## Что входит в систему

- HTTP API для постановки, просмотра и отмены проверок, контракт в OpenAPI
- Исполнители проверок: структура файлов, разделы шаблона, размер PR, стиль Markdown. Новая проверка добавляется без изменения диспетчера
- Хранение истории проверок и результатов: SQLite на прототипе, PostgreSQL в итоговой версии
- Адаптер GitHub API с timeout, повторными попытками и fake-сервером для тестов
- Автотесты и CI, логи с correlation ID, health check, запуск одной командой через Docker Compose

## Что точно не входит

- Запуск кода студентов: для этого нужна песочница, это вне рамок проекта
- Оценка содержания работы: это задача LLM во втором семестре
- Веб-интерфейс: результаты видны в комментарии PR и через API
- Учётные записи и роли пользователей: доступ к API по одному токену
- Другие платформы, кроме GitHub

## Шов для LLM

Во втором семестре появится ещё один исполнитель — LLM-рецензент. Он будет оценивать содержательную часть работы по критериям задания и возвращать результат в том же формате ToolResult. Диспетчер и API при этом не меняются.

## Стек

Python 3.12, FastAPI, SQLAlchemy, Alembic, SQLite → PostgreSQL, httpx, pytest, Docker Compose, GitHub Actions

## Запуск (практика 4)

Установка зависимостей:

```
pip install -r requirements-dev.txt
```

Накатить схему БД миграциями (не create_all) на пустую базу:

```
alembic upgrade head
```

Запустить API:

```
uvicorn autocheck.api.app:app --reload
```

Прогнать все тесты одной командой:

```
pytest
```

Тесты с измерением покрытия (порог 90%, как в CI):

```
pytest --cov=autocheck --cov-report=term-missing --cov-fail-under=90
```

- Тесты запускаются в CI на каждый PR (`.github/workflows/ci.yml`): падение тестов или покрытия ниже 90% делает проверку красной. Текущее покрытие — около 98%.
- Стратегия тестирования: [docs/testing.md](docs/testing.md).

## Внешняя интеграция и fake-сервер (практика 6)

Получение списка файлов и содержимого PR из GitHub REST API вынесено в адаптер `autocheck/adapters/github.py` (`GitHubAdapter`), проверку HTTP-контракта и структуры тела — в `autocheck/adapters/contract.py`, а таймауты и ограниченные повторы — в `autocheck/adapters/resilience.py`.

Адрес GitHub API подменяется через переменную `AUTOCHECK_GITHUB_URL` (по умолчанию `https://api.github.com`). Для тестов и CI используется локальный управляемый fake-сервер `tests/fake_github.py`, поэтому тесты не требуют сети и токенов GitHub.

Запуск интеграционных и контрактных тестов практики 6 одной командой:

```
pytest tests/test_github_adapter_contract.py tests/test_adapter_resilience.py tests/test_p6_regression.py
```
- API: `POST /checks` (идемпотентно по заголовку `Idempotency-Key`), `GET /checks/{id}`, `GET /checks/{id}/result`, `POST /checks/{id}/cancel`, `GET /health`.
- Контракт, сгенерированный из кода: [docs/api/openapi-p4.json](docs/api/openapi-p4.json). Живой контракт также на `/docs` и `/openapi.json`.
- Хранилище: SQLite, схема только через миграции (`migrations/`). Job и результаты переживают перезапуск.
- БД задаётся переменной `AUTOCHECK_DB_URL` (по умолчанию `sqlite:///autocheck.db`).

## Запуск после клонирования через Docker Compose и PostgreSQL (практика 7)

Поднимает приложение и серверную БД **PostgreSQL 16** одной командой без личных токенов (миграции Alembic применяются автоматически при старте контейнера):

```bash
cp .env.example .env
docker compose up --build -d
```

Проверка готовности и жизнеспособности сервиса:

```bash
curl -i http://localhost:8000/health/live
curl -i http://localhost:8000/health/ready
```

Перенос существующих данных из SQLite в PostgreSQL (с проверкой через API):

```bash
python scripts/migrate_sqlite_to_pg.py \
  --source sqlite:///autocheck.db \
  --target postgresql+psycopg://autocheck:autocheck_dev@localhost:5432/autocheck
```

Прогон тестов:

```bash
pytest --cov=autocheck --cov-report=term-missing --cov-fail-under=90
```

Остановка сервисов (с сохранением или удалением тома БД):

```bash
docker compose down      # остановить контейнеры
docker compose down -v   # остановить и очистить том PostgreSQL
```

## Агент-советчик и решение оператора (практика 8)

Для завершённой Проверки (`Check`) оператор может запросить рекомендацию у локального `MockAdvisorTool` (без LLM и ключей) и зафиксировать решение (`accept` / `reject`) с обязательным комментарием. Принятие совета не меняет исход Job и не запускает повторных обращений к GitHub API.

- План и границы агента: [docs/p8-plan.md](docs/p8-plan.md)
- Контракт предложения и API: [docs/p8-contract.md](docs/p8-contract.md)

Демонстрация из чистого клона (после `cp .env.example .env && docker compose up --build -d`):

```bash
# 1. Создать завершённую Проверку (Job)
curl -s -X POST http://localhost:8000/checks \
  -H "Content-Type: application/json" \
  -H "X-Correlation-ID: demo-create-1" \
  -d '{"repo":"AIProgramIngeneering2026/Zadania","pr_number":80,"head_sha":"demo","checks":["structure"],"params":{"structure":{"root":"teams/emotion/"}},"files":{"teams/emotion/p8.md":"# ok"}}'

# 2. Запросить совет mock-агента (подставьте <job_id>)
curl -s -X POST http://localhost:8000/checks/<job_id>/advisory \
  -H "X-Correlation-ID: demo-advisory-2"

# 3. Записать решение оператора (подставьте <job_id> и <advisory_id>)
curl -s -X POST http://localhost:8000/checks/<job_id>/advisory/decision \
  -H "Content-Type: application/json" \
  -H "X-Correlation-ID: demo-decision-3" \
  -d '{"advisory_id":"<advisory_id>","decision":"accept","comment":"Проверено дежурным"}'

# 4. Прочитать сохранённые предложение и решение (переживают перезапуск)
curl -s http://localhost:8000/checks/<job_id>/advisory
```

Запуск всех тестов практики 8:

```bash
pytest tests/test_advisor_contract.py tests/test_mock_advisor.py tests/test_p8_migration.py tests/test_p8_scenarios.py tests/test_p8_logging.py -v
```

## Документы

- [docs/requirements.md](docs/requirements.md) — сценарии и критерии приёмки
- [docs/testing.md](docs/testing.md) — стратегия тестирования
- [CONTRIBUTING.md](CONTRIBUTING.md) — правила работы в репозитории
