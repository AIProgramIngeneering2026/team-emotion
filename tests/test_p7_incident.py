"""Воспроизведение отказа внешней зависимости и разбор по журналу (пункт 7.6)."""
from __future__ import annotations

import json
import logging

from autocheck.adapters.github import GitHubAdapter
from autocheck.api.deps import build_registry
from autocheck.api.service import CheckService
from autocheck.logging_utils import LOGGER_NAME
from tests.fake_github import FakeGitHubServer


def test_reproduce_external_timeout_incident_in_logs(client, monkeypatch, caplog):
    """7.6: воспроизводит таймаут внешней зависимости GitHub API и проверяет события журнала."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    fake_secret = "ghp_INCIDENT_SECRET_TOKEN_000"

    with FakeGitHubServer() as server:
        # Имитируем медленный внешний сервер (0.4с при таймауте клиента 0.1с)
        server.delay_s = 0.4
        orig_init = GitHubAdapter.__init__

        def _short_timeout_init(self, *args, **kwargs):
            kwargs["timeout"] = 0.1
            kwargs["token"] = fake_secret
            orig_init(self, *args, **kwargs)

        monkeypatch.setattr(GitHubAdapter, "__init__", _short_timeout_init)
        monkeypatch.setenv("AUTOCHECK_GITHUB_URL", server.base_url)

        resp = client.post(
            "/checks",
            headers={
                "X-Correlation-ID": "inc-p7-req-001",
                "Idempotency-Key": "inc-p7-idem-001",
                "Authorization": f"Bearer {fake_secret}",
            },
            json={
                "repo": "AIProgramIngeneering2026/Zadania",
                "pr_number": 76,
                "head_sha": "sha-p7-incident",
                "checks": ["structure"],
                "params": {"structure": {"root": "teams/emotion/"}},
            },
        )

    assert resp.status_code == 201
    data = resp.json()
    job_id = data["id"]
    assert data["status"] == "error"
    assert data["error_reason"] == "github_unavailable"

    # Последующий запрос состояния имеет свой correlation_id, но тот же job_id
    status_resp = client.get(
        f"/checks/{job_id}",
        headers={"X-Correlation-ID": "inc-p7-status-002"},
    )
    assert status_resp.status_code == 200
    assert status_resp.json()["status"] == "error"

    events = [json.loads(r.getMessage()) for r in caplog.records if r.name == LOGGER_NAME]
    req_events = [
        e for e in events
        if e.get("correlation_id") in ("inc-p7-req-001", "inc-p7-status-002")
        or e.get("job_id") == job_id
    ]

    # В журнале есть старт, предусмотренный отказ github_unavailable и последующий запрос статуса
    assert any(e["event"] == "job_started" and e["job_id"] == job_id for e in req_events)
    finished = next(e for e in req_events if e["event"] == "job_finished" and e["job_id"] == job_id)
    assert finished["outcome"] == "error"
    assert finished["error_code"] == "github_unavailable"
    assert finished["creation_correlation_id"] == "inc-p7-req-001"

    queried = next(e for e in req_events if e["event"] == "job_status_queried" and e["job_id"] == job_id)
    assert queried["correlation_id"] == "inc-p7-status-002"
    assert queried["outcome"] == "error"

    # Секреты в лог не попали
    raw = "\n".join(json.dumps(e, ensure_ascii=False) for e in req_events)
    assert fake_secret not in raw
