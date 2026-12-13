"""Управляемый локальный fake-сервер GitHub REST API для тестов и CI (пункт 6.6).

Работает на свободном локальном порту (127.0.0.1:0) без сети и токенов.
Поддерживает переключение режимов для воспроизведения успешных ответов и сбоев.
"""
from __future__ import annotations

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


class FakeGitHubServer:
    """Локальный HTTP-сервер, имитирующий GitHub REST API (/pulls/{n}/files и /contents/{path})."""

    def __init__(self) -> None:
        self.mode: str = "ok"
        self.delay_s: float = 0.0
        self.fail_times: int = 0
        self.request_count: int = 0
        self.requests: list[str] = []
        self.files_payload: list[dict] = [
            {"filename": "teams/emotion/p6.md", "status": "added"},
        ]
        self.file_contents: dict[str, str] = {
            "templates/p6.md": "## Итог\nШаблон\n",
            "teams/emotion/p6.md": "## Итог\nОтчёт готов\n",
        }

        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # pragma: no cover
                return

            def _send(self, status: int, body: bytes, headers: dict[str, str]) -> None:
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                server_ref.request_count += 1
                server_ref.requests.append(self.path)

                if server_ref.delay_s > 0:
                    time.sleep(server_ref.delay_s)

                ok_headers = {
                    "Content-Type": "application/json; charset=utf-8",
                    "X-GitHub-Media-Type": "github.v3; format=json",
                }

                mode = server_ref.mode
                if mode == "flaky_503" and server_ref.request_count <= server_ref.fail_times:
                    body = json.dumps({"message": "Service Unavailable"}).encode("utf-8")
                    self._send(503, body, ok_headers)
                    return

                if mode == "not_found":
                    body = json.dumps({"message": "Not Found"}).encode("utf-8")
                    self._send(404, body, ok_headers)
                    return

                if mode == "bad_content_type":
                    body = json.dumps(server_ref.files_payload).encode("utf-8")
                    self._send(
                        200,
                        body,
                        {"Content-Type": "text/plain; charset=utf-8", "X-GitHub-Media-Type": "github.v3"},
                    )
                    return

                if mode == "missing_header":
                    body = json.dumps(server_ref.files_payload).encode("utf-8")
                    self._send(200, body, {"Content-Type": "application/json"})
                    return

                if mode == "corrupted_files_payload":
                    # 6.3: HTTP 200 OK и валидные заголовки, валидный JSON,
                    # но в элементе списка файлов отсутствует обязательное поле filename.
                    body = json.dumps([{"status": "added"}]).encode("utf-8")
                    self._send(200, body, ok_headers)
                    return

                parsed = urlparse(self.path)
                if parsed.path.endswith("/files"):
                    body = json.dumps(server_ref.files_payload).encode("utf-8")
                    self._send(200, body, ok_headers)
                    return

                if "/contents/" in parsed.path:
                    rel_path = parsed.path.split("/contents/", 1)[1]
                    if rel_path not in server_ref.file_contents:
                        body = json.dumps({"message": "Not Found"}).encode("utf-8")
                        self._send(404, body, ok_headers)
                        return
                    raw = server_ref.file_contents[rel_path].encode("utf-8")
                    payload = {
                        "encoding": "base64",
                        "size": len(raw),
                        "content": base64.b64encode(raw).decode("ascii"),
                    }
                    self._send(200, json.dumps(payload).encode("utf-8"), ok_headers)
                    return

                self._send(404, b'{"message":"unknown route"}', ok_headers)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address
        return f"http://{host}:{port}"

    def start(self) -> "FakeGitHubServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2.0)

    def __enter__(self) -> "FakeGitHubServer":
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.stop()
