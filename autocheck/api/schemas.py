"""Схемы запросов и ответов. Контракт API, из которого FastAPI генерирует OpenAPI."""
from __future__ import annotations

from pydantic import BaseModel, Field


class CheckCreate(BaseModel):
    repo: str = Field(..., examples=["AIProgramIngeneering2026/Zadania"])
    pr_number: int = Field(..., ge=1, examples=[268])
    checks: list[str] = Field(..., min_length=1, examples=[["structure", "sections"]])
    params: dict = Field(default_factory=dict)
    head_sha: str = Field(default="local", examples=["abc123"])
    # files — источник PR для прототипа (как InMemorySource). В проде заменяется GitHubAdapter.
    files: dict[str, str] = Field(default_factory=dict)
    base: dict[str, str] = Field(default_factory=dict)


class ProblemOut(BaseModel):
    message: str
    path: str | None = None


class ResultOut(BaseModel):
    status: str
    problems: list[ProblemOut] = Field(default_factory=list)
    error_reason: str | None = None


class CheckOut(BaseModel):
    id: str
    repo: str
    pr_number: int
    checks: list[str]
    status: str
    head_sha: str | None = None
    error_reason: str | None = None
    results: dict[str, ResultOut] = Field(default_factory=dict)


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict = Field(default_factory=dict)


class ErrorOut(BaseModel):
    error: ErrorBody


class EvidenceOut(BaseModel):
    field: str
    value: object


class AdvisoryOut(BaseModel):
    id: str
    check_id: str
    status: str
    action: str
    reason: str
    evidence: list[EvidenceOut]
    confidence: float
    created_at: str


class DecisionCreate(BaseModel):
    advisory_id: str = Field(..., min_length=1)
    decision: str = Field(..., examples=["accept"])
    comment: str = Field(..., min_length=1)


class DecisionOut(BaseModel):
    advisory_id: str
    check_id: str
    decision: str
    comment: str
    decided_at: str


class AdvisoryBundleOut(BaseModel):
    advisory: AdvisoryOut
    decision: DecisionOut | None = None
