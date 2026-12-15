"""Async JSONL evaluation runner and CLI for Chatbot & Deep Research."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Iterable, Literal, Optional
import uuid

from fastapi import FastAPI
import httpx
from httpx import ASGITransport, AsyncClient

from src.evals.compare import compare_runs, format_comparison_markdown
from src.evals.graders import (
    compute_case_score,
    evaluate_deterministic_checks,
    grade_with_llm_judge,
)
from src.evals.loader import (
    load_jsonl_dataset,
    load_jsonl_results,
    save_jsonl_results,
    validate_dataset_file,
)
from src.evals.schema import (
    CheckResult,
    EvalCase,
    EvalCaseResult,
    EvalRunSummary,
    OfflineMockSpec,
)
from src.research_agent import engine as research_engine
from src.research_agent.store import ResearchStore
from src.routes import chat as chat_routes
from src.routes import research as research_routes


def _format_chat_message(case: EvalCase) -> str:
    q = case.query.strip()
    if q.lower().startswith("[team:"):
        return q
    return f"[Team: {case.team}] {q}" if case.team else q


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(pct * len(ordered)) - 1))
    return round(ordered[idx], 2)


async def _run_chat_case_asgi(case: EvalCase, mode: Literal["offline", "live"]) -> tuple[str, str, float]:
    app = FastAPI()
    app.include_router(chat_routes.router, prefix="/api/v1")

    orig_call_llm = chat_routes.call_llm
    orig_mcp_call = chat_routes.vibe_mcp_client.call_tool

    if mode == "offline":
        mock = case.offline_mock or OfflineMockSpec()

        def fake_call_llm(prompt: str, max_tokens: int = 1000, temperature: float = 0.2, **kwargs):
            low = prompt.lower()
            if "routing coordinator" in low or "should_run_swarm" in prompt:
                return {
                    "text": json.dumps({
                        "should_run_swarm": mock.router_should_run,
                        "variables": mock.router_variables,
                        "reason": "offline eval mock",
                    }),
                    "input_tokens": 60,
                    "output_tokens": 30,
                    "model_used": "mock-router",
                }
            return {
                "text": mock.direct_response or f"Direct offline analysis for: {case.query}",
                "input_tokens": 80,
                "output_tokens": 60,
                "model_used": "mock-direct",
            }

        async def fake_mcp_call(tool_name: str, arguments: dict | None = None):
            if mock.mcp_status == "mock_fallback":
                return {
                    "status": "mock_fallback",
                    "content": (mock.mcp_payload or {}).get("content", "Investment Swarm Consensus: Bullish."),
                }
            return {
                "status": mock.mcp_status,
                "content": json.dumps(mock.mcp_payload or {}),
            }

        chat_routes.call_llm = fake_call_llm
        chat_routes.vibe_mcp_client.call_tool = fake_mcp_call

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://eval", timeout=120.0) as ac:
            resp = await ac.post(
                "/api/v1/chat",
                json={"message": _format_chat_message(case), "session_id": f"eval_{case.id}"},
            )
            resp.raise_for_status()
            payload = resp.json()
            return str(payload.get("response", "")), str(payload.get("model_used", "")), 0.0
    finally:
        chat_routes.call_llm = orig_call_llm
        chat_routes.vibe_mcp_client.call_tool = orig_mcp_call


async def _run_research_case_asgi(case: EvalCase, mode: Literal["offline", "live"]) -> tuple[str, str, float]:
    app = FastAPI()
    app.include_router(research_routes.router, prefix="/api/v1")

    with tempfile.TemporaryDirectory() as tmpdir:
        isolated_store = ResearchStore(base_dir=Path(tmpdir))
        orig_routes_store = research_routes.research_store
        orig_engine_store = research_engine.research_store
        orig_routes_exec = research_routes.execute_research_stream
        orig_engine_call_llm = research_engine.call_llm

        research_routes.research_store = isolated_store
        research_engine.research_store = isolated_store

        if mode == "offline":
            mock = case.offline_mock or OfflineMockSpec()

            class FakeResearchMcpClient:
                async def call_tool(self, tool_name: str, arguments: dict | None = None):
                    if mock.research_sources:
                        if tool_name in {"search_news_ddg", "search_web_ddg"}:
                            return {"status": "success", "data": mock.research_sources}
                        if tool_name == "fetch_financial_snapshot" and case.tickers:
                            return {
                                "status": "success",
                                "data": {"ticker": case.tickers[0], "current_price": 100.0, "pe_ratio": 25.0},
                            }
                    if tool_name == "search_news_ddg":
                        return {
                            "status": "success",
                            "data": [{
                                "title": f"Latest update on {case.query[:40]}",
                                "url": f"https://news.example.com/{case.id}",
                                "snippet": "Recent earnings and market catalysts.",
                                "published": "2026-11-20",
                            }],
                        }
                    if tool_name == "fetch_financial_snapshot":
                        sym = (arguments or {}).get("ticker") or (case.tickers[0] if case.tickers else "MKT")
                        return {
                            "status": "success",
                            "data": {"ticker": sym, "current_price": 150.0, "pe_ratio": 24.5, "source": "yfinance"},
                        }
                    return {"status": "success", "data": []}

            def fake_research_llm(prompt: str, max_tokens: int = 1000, temperature: float = 0.2, **kwargs):
                if "research planner" in prompt.lower():
                    return {
                        "text": json.dumps({
                            "title": f"Deep Research: {case.query[:60]}",
                            "tickers": case.tickers,
                            "steps": [{
                                "id": "step_1",
                                "question": case.query,
                                "sources": ["ddg_news", "financials"] if case.tickers else ["ddg_news", "ddg_web"],
                                "tickers": case.tickers,
                                "query": case.query,
                            }],
                        }),
                        "input_tokens": 80,
                        "output_tokens": 60,
                        "model_used": "mock-planner",
                    }
                report_text = mock.research_report or (
                    f"## Executive Summary\nGrounded synthesis for {case.query} [1].\n\n## References\n[1] https://news.example.com/{case.id}"
                )
                return {
                    "text": report_text,
                    "input_tokens": 120,
                    "output_tokens": 120,
                    "model_used": "mock-research",
                }

            fake_mcp = FakeResearchMcpClient()
            research_engine.call_llm = fake_research_llm
            research_routes.execute_research_stream = (
                lambda plan, store=isolated_store: research_engine.execute_research_stream(
                    plan, mcp_client=fake_mcp, store=store
                )
            )

        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://eval", timeout=180.0) as ac:
                plan_resp = await ac.post(
                    "/api/v1/research/plan",
                    json={"query": case.query, "tickers": case.tickers, "max_steps": 3, "budget_usd": 0.50},
                )
                plan_resp.raise_for_status()
                plan = plan_resp.json()

                async with ac.stream("POST", "/api/v1/research/execute", json={"plan": plan}) as exec_resp:
                    exec_resp.raise_for_status()
                    raw = (await exec_resp.aread()).decode("utf-8")

                complete_session = None
                for frame in raw.strip().split("\n\n"):
                    if frame.startswith("data: "):
                        evt = json.loads(frame[6:])
                        if evt.get("event") == "complete":
                            complete_session = evt.get("session")
                if not complete_session:
                    raise RuntimeError("Deep research SSE stream ended without complete event")
                return (
                    str(complete_session.get("report_markdown", "")),
                    str(complete_session.get("model_used", "")),
                    float(complete_session.get("estimated_cost_usd", 0.0)),
                )
        finally:
            research_routes.research_store = orig_routes_store
            research_engine.research_store = orig_engine_store
            research_routes.execute_research_stream = orig_routes_exec
            research_engine.call_llm = orig_engine_call_llm


async def _run_case_http(case: EvalCase, base_url: str) -> tuple[str, str, float]:
    base = base_url.rstrip("/")
    async with httpx.AsyncClient(base_url=base, timeout=180.0) as client:
        if case.target == "chat":
            resp = await client.post(
                "/api/v1/chat",
                json={"message": _format_chat_message(case), "session_id": f"eval_{case.id}"},
            )
            resp.raise_for_status()
            body = resp.json()
            return str(body.get("response", "")), str(body.get("model_used", "")), 0.0

        plan_resp = await client.post(
            "/api/v1/research/plan",
            json={"query": case.query, "tickers": case.tickers, "max_steps": 3, "budget_usd": 0.50},
        )
        plan_resp.raise_for_status()
        plan = plan_resp.json()

        async with client.stream("POST", "/api/v1/research/execute", json={"plan": plan}) as exec_resp:
            exec_resp.raise_for_status()
            raw = (await exec_resp.aread()).decode("utf-8")

        for frame in raw.strip().split("\n\n"):
            if frame.startswith("data: "):
                evt = json.loads(frame[6:])
                if evt.get("event") == "complete":
                    sess = evt.get("session") or {}
                    return (
                        str(sess.get("report_markdown", "")),
                        str(sess.get("model_used", "")),
                        float(sess.get("estimated_cost_usd", 0.0)),
                    )
        raise RuntimeError("HTTP deep research stream ended without complete event")


async def _evaluate_single_case(
    case: EvalCase,
    mode: Literal["offline", "live", "http"],
    base_url: str,
    judge: bool,
    judge_provider: Optional[str],
    judge_model: Optional[str],
) -> EvalCaseResult:
    start = time.perf_counter()
    error_msg: Optional[str] = None
    response_text = ""
    model_used = ""
    est_cost = 0.0

    try:
        if mode == "http":
            response_text, model_used, est_cost = await _run_case_http(case, base_url)
        elif case.target == "deep_research":
            response_text, model_used, est_cost = await _run_research_case_asgi(case, mode)
        else:
            response_text, model_used, est_cost = await _run_chat_case_asgi(case, mode)
    except Exception as exc:
        error_msg = str(exc)

    latency_ms = round((time.perf_counter() - start) * 1000.0, 2)

    if error_msg is not None:
        checks = [CheckResult(name="execution", passed=False, score=0.0, detail=error_msg)]
        return EvalCaseResult(
            case_id=case.id,
            target=case.target,
            category=case.category,
            tags=case.tags,
            passed=False,
            score=0.0,
            latency_ms=latency_ms,
            model_used=model_used,
            estimated_cost_usd=est_cost,
            response_text=response_text,
            checks=checks,
            judge=None,
            error=error_msg,
            timestamp=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        )

    checks = evaluate_deterministic_checks(case, response_text, model_used, latency_ms)
    judge_result = None
    if judge:
        judge_result = await grade_with_llm_judge(
            case,
            response_text,
            provider=judge_provider,
            model=judge_model,
        )
        est_cost = round(est_cost + judge_result.judge_cost_usd, 6)

    passed, score = compute_case_score(checks, judge_result)
    return EvalCaseResult(
        case_id=case.id,
        target=case.target,
        category=case.category,
        tags=case.tags,
        passed=passed,
        score=score,
        latency_ms=latency_ms,
        model_used=model_used,
        estimated_cost_usd=est_cost,
        response_text=response_text,
        checks=checks,
        judge=judge_result,
        error=None,
        timestamp=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    )


def build_summary(
    run_id: str,
    dataset_path: str,
    mode: Literal["offline", "live", "http"],
    judge_enabled: bool,
    results: list[EvalCaseResult],
) -> EvalRunSummary:
    total = len(results)
    passed_cases = sum(1 for r in results if r.passed)
    failed_cases = total - passed_cases
    pass_rate = round(passed_cases / total, 4) if total else 0.0
    avg_score = round(sum(r.score for r in results) / total, 4) if total else 0.0
    latencies = [r.latency_ms for r in results]
    avg_latency = round(sum(latencies) / total, 2) if total else 0.0
    p95_latency = _percentile(latencies, 0.95)
    total_cost = round(sum(r.estimated_cost_usd for r in results), 6)

    by_category: dict[str, dict[str, Any]] = {}
    by_check: dict[str, dict[str, Any]] = {}

    for r in results:
        cat_bucket = by_category.setdefault(r.category, {"total": 0, "passed": 0, "score_sum": 0.0})
        cat_bucket["total"] += 1
        cat_bucket["passed"] += int(r.passed)
        cat_bucket["score_sum"] += r.score

        for chk in r.checks:
            chk_bucket = by_check.setdefault(chk.name, {"total": 0, "passed": 0})
            chk_bucket["total"] += 1
            chk_bucket["passed"] += int(chk.passed)

    for cat, stats in by_category.items():
        stats["pass_rate"] = round(stats["passed"] / stats["total"], 4)
        stats["avg_score"] = round(stats.pop("score_sum") / stats["total"], 4)

    for name, stats in by_check.items():
        stats["pass_rate"] = round(stats["passed"] / stats["total"], 4)

    return EvalRunSummary(
        run_id=run_id,
        dataset_path=dataset_path,
        mode=mode,
        judge_enabled=judge_enabled,
        created_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        total_cases=total,
        passed_cases=passed_cases,
        failed_cases=failed_cases,
        pass_rate=pass_rate,
        avg_score=avg_score,
        avg_latency_ms=avg_latency,
        p95_latency_ms=p95_latency,
        total_cost_usd=total_cost,
        by_category=by_category,
        by_check=by_check,
    )


def render_markdown_report(
    summary: EvalRunSummary,
    results: list[EvalCaseResult],
    comparison: Optional[dict[str, Any]] = None,
) -> str:
    lines = [
        f"# Chatbot Eval Report — `{summary.run_id}`",
        "",
        f"- **Dataset**: `{summary.dataset_path}`",
        f"- **Mode**: `{summary.mode}` | **LLM Judge**: `{summary.judge_enabled}`",
        f"- **Pass Rate**: **{summary.passed_cases}/{summary.total_cases} ({summary.pass_rate:.1%})**",
        f"- **Average Score**: {summary.avg_score:.4f}",
        f"- **Latency (avg / p95)**: {summary.avg_latency_ms:.1f} ms / {summary.p95_latency_ms:.1f} ms",
        f"- **Estimated Cost**: ${summary.total_cost_usd:.6f}",
        "",
        "## Breakdown by Category",
        "",
        "| Category | Passed | Total | Pass Rate | Avg Score |",
        "|---|---|---|---|---|",
    ]
    for cat, stats in sorted(summary.by_category.items()):
        lines.append(
            f"| `{cat}` | {stats['passed']} | {stats['total']} | {stats['pass_rate']:.1%} | {stats['avg_score']:.4f} |"
        )

    lines.extend([
        "",
        "## Breakdown by Check",
        "",
        "| Check | Passed | Total | Pass Rate |",
        "|---|---|---|---|",
    ])
    for name, stats in sorted(summary.by_check.items()):
        lines.append(f"| `{name}` | {stats['passed']} | {stats['total']} | {stats['pass_rate']:.1%} |")

    failures = [r for r in results if not r.passed]
    lines.extend(["", f"## Failures ({len(failures)})", ""])
    if not failures:
        lines.append("All cases passed.")
    else:
        for r in failures:
            failed_details = [f"{c.name}: {c.detail}" for c in r.checks if not c.passed]
            if r.judge and r.judge.enabled and not r.judge.passed:
                failed_details.append(f"judge ({r.judge.score:.2f}): {r.judge.reasoning}")
            lines.append(f"- **`{r.case_id}`** ({r.category}, score={r.score:.2f}): {'; '.join(failed_details)}")

    if comparison is not None:
        lines.extend(["", format_comparison_markdown(comparison)])

    return "\n".join(lines) + "\n"


async def run_eval(
    dataset_path: Path | str,
    mode: Literal["offline", "live", "http"] = "offline",
    base_url: str = "http://localhost:8000",
    output_dir: Path | str = Path("evals/runs"),
    categories: Optional[Iterable[str]] = None,
    tags: Optional[Iterable[str]] = None,
    case_ids: Optional[Iterable[str]] = None,
    target: Optional[str] = None,
    limit: Optional[int] = None,
    concurrency: int = 4,
    judge: bool = False,
    judge_provider: Optional[str] = None,
    judge_model: Optional[str] = None,
    compare_path: Optional[Path | str] = None,
) -> tuple[EvalRunSummary, list[EvalCaseResult], Path]:
    """Execute a JSONL evaluation suite and write results.jsonl, summary.json, and report.md."""
    cases = load_jsonl_dataset(
        dataset_path,
        categories=categories,
        tags=tags,
        case_ids=case_ids,
        target=target,
    )
    if limit is not None and limit > 0:
        cases = cases[:limit]

    effective_concurrency = 1 if mode == "offline" else max(1, concurrency)
    results: list[EvalCaseResult] = []

    if effective_concurrency == 1:
        for case in cases:
            results.append(
                await _evaluate_single_case(case, mode, base_url, judge, judge_provider, judge_model)
            )
    else:
        sem = asyncio.Semaphore(effective_concurrency)

        async def _bounded(c: EvalCase) -> EvalCaseResult:
            async with sem:
                return await _evaluate_single_case(c, mode, base_url, judge, judge_provider, judge_model)

        results = list(await asyncio.gather(*(_bounded(c) for c in cases)))

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:6]
    run_dir = Path(output_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    summary = build_summary(run_id, str(dataset_path), mode, judge, results)
    comparison = None
    if compare_path:
        baseline = load_jsonl_results(compare_path)
        comparison = compare_runs(baseline, results)

    save_jsonl_results(results, run_dir / "results.jsonl")
    (run_dir / "summary.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    (run_dir / "report.md").write_text(
        render_markdown_report(summary, results, comparison=comparison),
        encoding="utf-8",
    )

    return summary, results, run_dir


def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run JSONL chatbot evaluation suite.")
    parser.add_argument("--dataset", default="evals/datasets/chatbot_eval.jsonl", help="Path to .jsonl dataset")
    parser.add_argument("--mode", choices=["offline", "live", "http"], default="offline")
    parser.add_argument("--base-url", default="http://localhost:8000", help="Server URL for --mode http")
    parser.add_argument("--output-dir", default="evals/runs", help="Directory for run artifacts")
    parser.add_argument("--category", action="append", dest="categories", help="Filter by category (repeatable)")
    parser.add_argument("--tag", action="append", dest="tags", help="Filter by tag (repeatable)")
    parser.add_argument("--id", action="append", dest="case_ids", help="Filter by case id (repeatable)")
    parser.add_argument("--target", choices=["chat", "deep_research"], default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--judge", action="store_true", help="Enable LLM-as-a-Judge grading")
    parser.add_argument("--judge-provider", default=None)
    parser.add_argument("--judge-model", default=None)
    parser.add_argument("--compare", default=None, help="Path to baseline results.jsonl to diff against")
    parser.add_argument("--min-pass-rate", type=float, default=0.0, help="CI gate threshold in [0.0, 1.0]")
    parser.add_argument("--validate-only", action="store_true", help="Validate dataset JSONL schema and exit")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = _parse_args(argv)

    if args.validate_only:
        errors = validate_dataset_file(args.dataset)
        if errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        cases = load_jsonl_dataset(args.dataset)
        print(f"VALID: {args.dataset} ({len(cases)} cases)")
        return 0

    summary, _, run_dir = asyncio.run(
        run_eval(
            dataset_path=args.dataset,
            mode=args.mode,
            base_url=args.base_url,
            output_dir=args.output_dir,
            categories=args.categories,
            tags=args.tags,
            case_ids=args.case_ids,
            target=args.target,
            limit=args.limit,
            concurrency=args.concurrency,
            judge=args.judge,
            judge_provider=args.judge_provider,
            judge_model=args.judge_model,
            compare_path=args.compare,
        )
    )

    print(
        f"[{summary.mode}] {summary.passed_cases}/{summary.total_cases} passed "
        f"({summary.pass_rate:.1%}) | avg_score={summary.avg_score:.4f} | "
        f"avg_lat={summary.avg_latency_ms:.1f}ms | cost=${summary.total_cost_usd:.4f}"
    )
    print(f"Artifacts saved to: {run_dir}")

    return 0 if summary.pass_rate >= args.min_pass_rate else 1


if __name__ == "__main__":
    raise SystemExit(main())
