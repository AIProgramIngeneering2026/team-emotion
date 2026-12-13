"""Адаптеры внешних зависимостей (вне ядра autocheck.core)."""
from .contract import parse_file_content, parse_pr_files, validate_http_response
from .github import GitHubAdapter

__all__ = [
    "GitHubAdapter",
    "parse_file_content",
    "parse_pr_files",
    "validate_http_response",
]
