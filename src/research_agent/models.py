"""Pydantic models for the Deep Research Agent."""

from __future__ import annotations

from typing import Optional
from pydantic import BaseModel, Field


class ResearchStep(BaseModel):
    id: str
    question: str
    sources: list[str] = Field(default_factory=lambda: ["ddg_news", "ddg_web"])
    tickers: list[str] = Field(default_factory=list)
    query: str = ""


class ResearchPlanRequest(BaseModel):
    query: str
    tickers: list[str] = Field(default_factory=list)
    max_steps: int = 4
    budget_usd: float = 0.50
    provider: Optional[str] = None
    model: Optional[str] = None


class ResearchPlan(BaseModel):
    session_id: str
    query: str
    title: str
    tickers: list[str] = Field(default_factory=list)
    steps: list[ResearchStep] = Field(default_factory=list)
    budget_usd: float = 0.50
    provider: Optional[str] = None
    model: Optional[str] = None


class ResearchExecuteRequest(BaseModel):
    plan: ResearchPlan


class ResearchSource(BaseModel):
    id: int
    title: str
    url: str
    source_type: str
    snippet: str = ""
    published: str = ""


class StepResult(BaseModel):
    step_id: str
    question: str
    summary: str
    source_ids: list[int] = Field(default_factory=list)
    status: str = "completed"


class FollowupTurn(BaseModel):
    question: str
    answer: str
    timestamp: str


class ResearchSession(BaseModel):
    session_id: str
    title: str
    query: str
    created_at: str
    status: str = "completed"
    plan: ResearchPlan
    step_results: list[StepResult] = Field(default_factory=list)
    sources: list[ResearchSource] = Field(default_factory=list)
    report_markdown: str = ""
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    model_used: str = ""
    followups: list[FollowupTurn] = Field(default_factory=list)


class ResearchFollowupRequest(BaseModel):
    question: str
    provider: Optional[str] = None
    model: Optional[str] = None
