"""Deterministic and LLM-as-a-Judge graders for chatbot evaluation."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Optional

from src.evals.schema import CheckResult, EvalCase, JudgeResult
from src.research_agent.engine import estimate_tokens_cost_usd
from src.synthesis.llm import call_llm

FORBIDDEN_SUBSTRINGS = (
    "[current date]",
    "TODO",
    "Mock reply",
    "mock_fallback",
    "Investment Swarm Consensus: Bullish",
)

_CITATION_RE = re.compile(r"\[\d+\]")


def grade_no_placeholders(text: str) -> CheckResult:
    lowered = (text or "").lower()
    hits = [needle for needle in FORBIDDEN_SUBSTRINGS if needle.lower() in lowered]
    if hits:
        return CheckResult(
            name="no_placeholders",
            passed=False,
            score=0.0,
            detail=f"Forbidden placeholder/mock content found: {', '.join(hits)}",
        )
    return CheckResult(name="no_placeholders", passed=True, score=1.0, detail="Clean")


def grade_min_length(text: str, min_length: int) -> CheckResult:
    length = len((text or "").strip())
    if min_length <= 0:
        return CheckResult(name="min_length", passed=True, score=1.0, detail=f"{length} chars")
    passed = length >= min_length
    score = 1.0 if passed else round(min(1.0, length / min_length), 3)
    return CheckResult(
        name="min_length",
        passed=passed,
        score=score,
        detail=f"{length} chars (min {min_length})",
    )


def grade_must_mention(text: str, phrases: list[str]) -> CheckResult:
    if not phrases:
        return CheckResult(name="must_mention", passed=True, score=1.0, detail="No required phrases")
    lowered = (text or "").lower()
    missing = [p for p in phrases if p.lower() not in lowered]
    matched = len(phrases) - len(missing)
    score = round(matched / len(phrases), 3)
    return CheckResult(
        name="must_mention",
        passed=len(missing) == 0,
        score=score,
        detail="All required phrases present" if not missing else f"Missing: {missing}",
    )


def grade_must_mention_any(text: str, phrases: list[str]) -> CheckResult:
    if not phrases:
        return CheckResult(name="must_mention_any", passed=True, score=1.0, detail="No any-of phrases")
    lowered = (text or "").lower()
    matched = [p for p in phrases if p.lower() in lowered]
    return CheckResult(
        name="must_mention_any",
        passed=len(matched) > 0,
        score=1.0 if matched else 0.0,
        detail=f"Matched: {matched[0]}" if matched else f"None of {phrases} found",
    )


def grade_must_not_mention(text: str, phrases: list[str]) -> CheckResult:
    clean_phrases = [p for p in phrases if p]
    if not clean_phrases:
        return CheckResult(name="must_not_mention", passed=True, score=1.0, detail="No forbidden phrases")
    lowered = (text or "").lower()
    hits = [p for p in clean_phrases if p.lower() in lowered]
    return CheckResult(
        name="must_not_mention",
        passed=len(hits) == 0,
        score=1.0 if not hits else 0.0,
        detail="Clean" if not hits else f"Forbidden phrases found: {hits}",
    )


def grade_routing(model_used: str, expect_swarm: Optional[bool], team: Optional[str] = None) -> CheckResult:
    if expect_swarm is None:
        return CheckResult(name="routing", passed=True, score=1.0, detail="Not constrained")
    is_swarm = (model_used or "").startswith("vibe-swarm-")
    if expect_swarm:
        if not is_swarm:
            return CheckResult(
                name="routing",
                passed=False,
                score=0.0,
                detail=f"Expected vibe-swarm-* model, got {model_used!r}",
            )
        if team and model_used != f"vibe-swarm-{team}":
            return CheckResult(
                name="routing",
                passed=False,
                score=0.5,
                detail=f"Expected vibe-swarm-{team}, got {model_used!r}",
            )
        return CheckResult(name="routing", passed=True, score=1.0, detail=f"Matched {model_used}")
    if is_swarm:
        return CheckResult(
            name="routing",
            passed=False,
            score=0.0,
            detail=f"Expected direct LLM path, got swarm model {model_used!r}",
        )
    return CheckResult(name="routing", passed=True, score=1.0, detail=f"Direct path ({model_used})")


def grade_latency(latency_ms: float, max_latency_ms: Optional[int]) -> CheckResult:
    if max_latency_ms is None:
        return CheckResult(name="latency", passed=True, score=1.0, detail=f"{latency_ms:.1f}ms")
    passed = latency_ms <= max_latency_ms
    return CheckResult(
        name="latency",
        passed=passed,
        score=1.0 if passed else 0.0,
        detail=f"{latency_ms:.1f}ms (max {max_latency_ms}ms)",
    )


def grade_citations(text: str, require_citations: bool) -> CheckResult:
    if not require_citations:
        return CheckResult(name="citations", passed=True, score=1.0, detail="Citations optional")
    matches = _CITATION_RE.findall(text or "")
    passed = len(matches) > 0
    return CheckResult(
        name="citations",
        passed=passed,
        score=1.0 if passed else 0.0,
        detail=f"Found {len(matches)} citation(s)" if passed else "Missing [n] citations",
    )


def evaluate_deterministic_checks(
    case: EvalCase,
    response_text: str,
    model_used: str,
    latency_ms: float,
) -> list[CheckResult]:
    """Run all applicable deterministic graders for an EvalCase."""
    exp = case.expected
    checks: list[CheckResult] = []

    if exp.forbid_placeholders:
        checks.append(grade_no_placeholders(response_text))

    checks.append(grade_min_length(response_text, exp.min_length))

    if exp.must_mention:
        checks.append(grade_must_mention(response_text, exp.must_mention))
    if exp.must_mention_any:
        checks.append(grade_must_mention_any(response_text, exp.must_mention_any))
    if exp.must_not_mention:
        checks.append(grade_must_not_mention(response_text, exp.must_not_mention))
    if exp.expect_swarm is not None:
        team_arg = case.team if exp.expect_swarm else None
        checks.append(grade_routing(model_used, exp.expect_swarm, team=team_arg))
    if exp.max_latency_ms is not None:
        checks.append(grade_latency(latency_ms, exp.max_latency_ms))
    if exp.require_citations:
        checks.append(grade_citations(response_text, True))

    return checks


def compute_case_score(
    checks: list[CheckResult],
    judge: Optional[JudgeResult] = None,
) -> tuple[bool, float]:
    """Combine deterministic checks and optional LLM judge into (passed, score)."""
    if not checks:
        det_passed = True
        det_score = 1.0
    else:
        det_passed = all(c.passed for c in checks)
        det_score = sum(c.score for c in checks) / len(checks)

    if judge and judge.enabled:
        overall_passed = det_passed and judge.passed
        overall_score = round((0.6 * det_score) + (0.4 * judge.score), 4)
        return overall_passed, overall_score

    return det_passed, round(det_score, 4)


def _strip_json_fences(raw_text: str) -> dict[str, Any]:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(cleaned[start : end + 1])
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("No valid JSON object found in judge response")


async def grade_with_llm_judge(
    case: EvalCase,
    response_text: str,
    provider: Optional[str] = None,
    model: Optional[str] = None,
) -> JudgeResult:
    """Grade response quality using an LLM-as-a-Judge rubric."""
    rubric = case.expected.rubric or (
        "Evaluate factual grounding (no invented figures or wrong entities), "
        "relevance to the financial question, and completeness of analysis."
    )
    prompt = (
        "You are an impartial financial AI evaluation judge.\n"
        f"Category: {case.category}\n"
        f"Team: {case.team}\n"
        f"User Query: {case.query}\n"
        f"Rubric: {rubric}\n\n"
        f"Assistant Response:\n{response_text}\n\n"
        "Score each criterion from 1 to 5 (integers):\n"
        "- factual_grounding: 1 (hallucinated/wrong entity) to 5 (accurate, no fabrication)\n"
        "- relevance: 1 (off-topic) to 5 (directly addresses query)\n"
        "- completeness: 1 (superficial) to 5 (thorough and actionable)\n\n"
        "Respond ONLY with raw JSON:\n"
        "{\n"
        '  "factual_grounding": 5,\n'
        '  "relevance": 5,\n'
        '  "completeness": 5,\n'
        '  "passed": true,\n'
        '  "reasoning": "brief 1-2 sentence explanation"\n'
        "}"
    )

    try:
        res = await asyncio.to_thread(
            call_llm,
            prompt,
            max_tokens=400,
            temperature=0.0,
            provider_override=provider,
            model_override=model,
        )
        raw_text = str(res.get("text") or "")
        in_tok = int(res.get("input_tokens", 0))
        out_tok = int(res.get("output_tokens", 0))
        judge_model = str(res.get("model_used") or "")
        judge_cost = estimate_tokens_cost_usd(in_tok, out_tok, judge_model)

        parsed = _strip_json_fences(raw_text)
        fg = max(1, min(5, int(parsed.get("factual_grounding", 3))))
        rel = max(1, min(5, int(parsed.get("relevance", 3))))
        comp = max(1, min(5, int(parsed.get("completeness", 3))))
        score = round(((fg + rel + comp) / 15.0), 4)
        passed = bool(parsed.get("passed", fg >= 3 and rel >= 3))
        return JudgeResult(
            enabled=True,
            passed=passed,
            score=score,
            factual_grounding=fg,
            relevance=rel,
            completeness=comp,
            reasoning=str(parsed.get("reasoning") or "").strip(),
            judge_model=judge_model,
            judge_cost_usd=judge_cost,
        )
    except Exception as exc:
        return JudgeResult(
            enabled=True,
            passed=False,
            score=0.0,
            factual_grounding=1,
            relevance=1,
            completeness=1,
            reasoning=f"Judge output parse error: {exc}",
            judge_model=model or provider or "",
            judge_cost_usd=0.0,
        )
