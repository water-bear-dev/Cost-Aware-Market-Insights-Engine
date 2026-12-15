"""Pydantic v2 schemas for the JSONL Chatbot Evaluation Framework."""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class EvalExpectation(BaseModel):
    expect_swarm: Optional[bool] = None
    expected_preset: Optional[str] = None
    expected_variables: dict[str, str] = Field(default_factory=dict)
    must_mention: list[str] = Field(default_factory=list)
    must_mention_any: list[str] = Field(default_factory=list)
    must_not_mention: list[str] = Field(default_factory=list)
    forbid_placeholders: bool = True
    min_length: int = 20
    max_latency_ms: Optional[int] = None
    require_citations: bool = False
    rubric: Optional[str] = None


class OfflineMockSpec(BaseModel):
    router_should_run: bool = False
    router_variables: dict[str, str] = Field(default_factory=dict)
    mcp_status: str = "success"
    mcp_payload: Optional[dict[str, Any]] = None
    direct_response: str = ""
    research_report: str = ""
    research_sources: list[dict[str, Any]] = Field(default_factory=list)


class EvalCase(BaseModel):
    id: str
    target: Literal["chat", "deep_research"] = "chat"
    category: str
    tags: list[str] = Field(default_factory=list)
    team: str = "investment"
    query: str
    tickers: list[str] = Field(default_factory=list)
    expected: EvalExpectation = Field(default_factory=EvalExpectation)
    offline_mock: Optional[OfflineMockSpec] = None


class CheckResult(BaseModel):
    name: str
    passed: bool
    score: float
    detail: str = ""


class JudgeResult(BaseModel):
    enabled: bool = False
    passed: bool = True
    score: float = 1.0
    factual_grounding: int = 5
    relevance: int = 5
    completeness: int = 5
    reasoning: str = ""
    judge_model: str = ""
    judge_cost_usd: float = 0.0


class EvalCaseResult(BaseModel):
    case_id: str
    target: str
    category: str
    tags: list[str] = Field(default_factory=list)
    passed: bool
    score: float
    latency_ms: float
    model_used: str = ""
    estimated_cost_usd: float = 0.0
    response_text: str = ""
    checks: list[CheckResult] = Field(default_factory=list)
    judge: Optional[JudgeResult] = None
    error: Optional[str] = None
    timestamp: str


class EvalRunSummary(BaseModel):
    run_id: str
    dataset_path: str
    mode: Literal["offline", "live", "http"]
    judge_enabled: bool
    created_at: str
    total_cases: int
    passed_cases: int
    failed_cases: int
    pass_rate: float
    avg_score: float
    avg_latency_ms: float
    p95_latency_ms: float
    total_cost_usd: float
    by_category: dict[str, dict[str, Any]] = Field(default_factory=dict)
    by_check: dict[str, dict[str, Any]] = Field(default_factory=dict)
