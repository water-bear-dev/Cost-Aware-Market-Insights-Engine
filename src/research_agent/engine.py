"""Deep Research Agent: planner, deterministic multi-step executor, synthesizer, and follow-up Q&A."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import re
import uuid
from typing import Any, AsyncIterator

import structlog

from src.clients.research_mcp import ResearchMcpClient, research_mcp_client
from src.clients.vibe_mcp import vibe_mcp_client
from src.config import settings
from src.cost_tracking.service import log_cost
from src.research_agent.models import (
    FollowupTurn,
    ResearchFollowupRequest,
    ResearchPlan,
    ResearchPlanRequest,
    ResearchSession,
    ResearchSource,
    ResearchStep,
    StepResult,
)
from src.research_agent.store import ResearchStore, research_store
from src.synthesis.llm import call_llm

logger = structlog.get_logger(__name__)

_ALLOWED_SOURCES = {"ddg_news", "ddg_web", "sec", "asx", "financials", "vibe_mcp"}
_TICKER_HINT_RE = re.compile(r"\b([A-Z]{2,5}(?:\.AX)?)\b")
_TICKER_STOPWORDS = {
    "AND", "ARE", "THE", "FOR", "WITH", "FROM", "THAT", "THIS", "WHAT", "HOW",
    "WHY", "SEC", "ASX", "USD", "AUD", "EPS", "ROE", "ROA", "QMJ", "IPO", "ETF",
    "AI", "VS", "OR", "IN", "ON", "OF", "TO", "BY", "IS", "IT", "AS", "AT",
}


def estimate_tokens_cost_usd(input_tokens: int, output_tokens: int, model_used: str) -> float:
    """Estimate USD cost using the same pricing table as src.cost_tracking.service."""
    model_lower = (model_used or "").lower()
    if model_lower.startswith("ollama"):
        return 0.0
    input_rate = 0.0
    output_rate = 0.0
    if "openai" in model_lower:
        input_rate, output_rate = 0.00015, 0.00060
    elif "anthropic" in model_lower:
        input_rate, output_rate = 0.00080, 0.00400
    elif "bedrock" in model_lower:
        input_rate, output_rate = 0.00025, 0.00125
    elif "local-mock" in model_lower:
        input_rate, output_rate = 0.00025, 0.00125
    return round((input_tokens / 1000.0) * input_rate + (output_tokens / 1000.0) * output_rate, 6)


def _extract_json(text: str) -> dict[str, Any]:
    """Extract a JSON object from LLM text, tolerating markdown fences or surrounding prose."""
    cleaned = (text or "").strip()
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
    raise ValueError("No valid JSON object found in LLM output")


def _normalize_tickers(raw_tickers: list[str], query: str) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for t in raw_tickers:
        sym = str(t).upper().strip()
        if sym and sym not in seen:
            seen.add(sym)
            cleaned.append(sym)
    if not cleaned:
        for match in _TICKER_HINT_RE.findall(query):
            if match not in _TICKER_STOPWORDS and match not in seen:
                seen.add(match)
                cleaned.append(match)
    return cleaned[:6]


def _build_fallback_plan(
    session_id: str,
    req: ResearchPlanRequest,
    tickers: list[str],
    max_steps: int,
) -> ResearchPlan:
    has_asx = any(t.endswith(".AX") for t in tickers) or "asx" in req.query.lower()
    has_us = any(not t.endswith(".AX") for t in tickers) or not has_asx
    filing_sources = []
    if has_us:
        filing_sources.append("sec")
    if has_asx:
        filing_sources.append("asx")
    if not filing_sources:
        filing_sources = ["sec", "ddg_web"]

    candidates = [
        ResearchStep(
            id="step_1",
            question=f"What are the latest news catalysts and market developments for: {req.query}?",
            sources=["ddg_news", "ddg_web"],
            tickers=tickers,
            query=req.query,
        ),
        ResearchStep(
            id="step_2",
            question="What do recent financial performance metrics, margins, and valuation ratios show?",
            sources=["financials", "ddg_web"] if tickers else ["ddg_web"],
            tickers=tickers,
            query=f"{' '.join(tickers) or req.query} financial performance earnings revenue margins",
        ),
        ResearchStep(
            id="step_3",
            question="What material disclosures appear in recent regulatory filings or exchange announcements?",
            sources=filing_sources,
            tickers=tickers,
            query=f"{' '.join(tickers) or req.query} filings announcements",
        ),
    ]
    return ResearchPlan(
        session_id=session_id,
        query=req.query,
        title=f"Deep Research: {req.query[:80]}",
        tickers=tickers,
        steps=candidates[:max_steps],
        budget_usd=req.budget_usd,
        provider=req.provider,
        model=req.model,
    )


async def generate_research_plan(req: ResearchPlanRequest) -> ResearchPlan:
    """Generate a structured, editable multi-step research plan."""
    session_id = uuid.uuid4().hex[:12]
    max_steps = max(1, min(req.max_steps, settings.research_max_steps))
    initial_tickers = _normalize_tickers(req.tickers, req.query)

    prompt = (
        "You are a senior equity and market research planner.\n"
        f"Break down the user's research question into at most {max_steps} focused sub-questions.\n"
        f"User Query: {req.query}\n"
        f"Hinted Tickers: {', '.join(initial_tickers) if initial_tickers else 'None provided'}\n\n"
        "Available sources per step (pick 1 to 3 relevant keys from this exact list):\n"
        "- 'ddg_news': recent financial/company news\n"
        "- 'ddg_web': broader web articles, analyst commentary, investing platforms\n"
        "- 'financials': yfinance valuation, revenue growth, margins, balance sheet metrics\n"
        "- 'sec': SEC EDGAR 10-K/10-Q/8-K filings (US stocks)\n"
        "- 'asx': ASX company announcements (Australian stocks ending in .AX)\n\n"
        "Respond ONLY with raw JSON matching this schema:\n"
        "{\n"
        '  "title": "Short report title",\n'
        '  "tickers": ["AAPL"],\n'
        '  "steps": [\n'
        "    {\n"
        '      "id": "step_1",\n'
        '      "question": "Specific sub-question to answer",\n'
        '      "sources": ["ddg_news", "financials"],\n'
        '      "tickers": ["AAPL"],\n'
        '      "query": "concise search keywords"\n'
        "    }\n"
        "  ]\n"
        "}"
    )

    try:
        llm_res = await asyncio.to_thread(
            call_llm,
            prompt,
            max_tokens=800,
            temperature=0.2,
            provider_override=req.provider,
            model_override=req.model,
        )
        parsed = _extract_json(llm_res.get("text", ""))
        tickers = _normalize_tickers(parsed.get("tickers") or initial_tickers, req.query)
        raw_steps = parsed.get("steps") or []
        steps: list[ResearchStep] = []
        for idx, raw in enumerate(raw_steps[:max_steps], start=1):
            if not isinstance(raw, dict):
                continue
            question = str(raw.get("question") or "").strip()
            if not question:
                continue
            raw_sources = [s for s in (raw.get("sources") or []) if s in _ALLOWED_SOURCES]
            step_tickers = _normalize_tickers(raw.get("tickers") or tickers, question)
            steps.append(
                ResearchStep(
                    id=str(raw.get("id") or f"step_{idx}"),
                    question=question,
                    sources=raw_sources or ["ddg_news", "ddg_web"],
                    tickers=step_tickers,
                    query=str(raw.get("query") or question).strip(),
                )
            )
        if not steps:
            return _build_fallback_plan(session_id, req, tickers, max_steps)

        return ResearchPlan(
            session_id=session_id,
            query=req.query,
            title=str(parsed.get("title") or f"Deep Research: {req.query[:80]}").strip(),
            tickers=tickers,
            steps=steps,
            budget_usd=req.budget_usd,
            provider=req.provider,
            model=req.model,
        )
    except Exception as exc:
        logger.warning("Research planner fell back to deterministic plan", error=str(exc))
        return _build_fallback_plan(session_id, req, initial_tickers, max_steps)


def _safe_log_cost(ticker: str, input_tokens: int, output_tokens: int, model_used: str) -> None:
    try:
        log_cost(ticker=ticker, input_tokens=input_tokens, output_tokens=output_tokens, model=model_used)
    except Exception as exc:
        logger.debug("Skipping DynamoDB cost logging", error=str(exc))


async def _gather_step_evidence(
    step: ResearchStep,
    plan: ResearchPlan,
    mcp_client: ResearchMcpClient,
) -> list[dict[str, str]]:
    """Deterministically execute MCP tool calls declared in step.sources."""
    step_tickers = step.tickers or plan.tickers
    search_q = step.query or step.question
    tasks: list[tuple[str, Any]] = []

    if "ddg_news" in step.sources:
        tasks.append(("ddg_news", mcp_client.call_tool("search_news_ddg", {"query": search_q, "max_results": 4})))
    if "ddg_web" in step.sources:
        tasks.append(("ddg_web", mcp_client.call_tool("search_web_ddg", {"query": search_q, "max_results": 4})))
    if "sec" in step.sources:
        for t in [sym for sym in step_tickers if not sym.endswith(".AX")][:3]:
            tasks.append(("sec", mcp_client.call_tool("fetch_sec_filings", {"ticker": t, "limit": 4})))
    if "asx" in step.sources:
        asx_tickers = [sym for sym in step_tickers if sym.endswith(".AX")] or step_tickers[:2]
        for t in asx_tickers[:3]:
            tasks.append(("asx", mcp_client.call_tool("fetch_asx_announcements", {"ticker": t, "limit": 4})))
    if "financials" in step.sources:
        for t in step_tickers[:4]:
            tasks.append(("financials", mcp_client.call_tool("fetch_financial_snapshot", {"ticker": t})))
    if "vibe_mcp" in step.sources and step_tickers:
        tasks.append((
            "vibe_mcp",
            vibe_mcp_client.call_tool(
                "run_swarm",
                {"preset_name": "investment_committee", "variables": {"target": step_tickers[0], "market": "US"}, "wait_seconds": 30},
            ),
        ))

    if not tasks:
        tasks.append(("ddg_news", mcp_client.call_tool("search_news_ddg", {"query": search_q, "max_results": 4})))

    responses = await asyncio.gather(*(coro for _, coro in tasks), return_exceptions=True)
    evidence_items: list[dict[str, str]] = []

    for (src_kind, _), resp in zip(tasks, responses):
        if isinstance(resp, Exception) or not isinstance(resp, dict):
            continue
        if src_kind == "vibe_mcp":
            if resp.get("status") == "success" and resp.get("content"):
                evidence_items.append({
                    "title": f"Vibe-Trading Swarm ({step_tickers[0]})",
                    "url": f"vibe-mcp://{step_tickers[0]}",
                    "source_type": "vibe_mcp",
                    "snippet": str(resp["content"])[:1200],
                    "published": "",
                })
            continue

        if resp.get("status") != "success":
            continue
        data = resp.get("data")
        if isinstance(data, list):
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                if src_kind == "sec":
                    title = f"{entry.get('ticker', '')} SEC {entry.get('form', '')} ({entry.get('filing_date', '')})".strip()
                    snippet = entry.get("description") or f"Filing {entry.get('form', '')} filed {entry.get('filing_date', '')}"
                    published = entry.get("filing_date", "")
                elif src_kind == "asx":
                    title = entry.get("title") or f"{entry.get('ticker', '')} ASX Announcement"
                    snippet = entry.get("snippet") or (
                        "Market sensitive announcement" if entry.get("market_sensitive") else "ASX announcement"
                    )
                    published = entry.get("published", "")
                else:
                    title = entry.get("title") or entry.get("url") or src_kind
                    snippet = entry.get("snippet") or ""
                    published = entry.get("published", "")
                url = str(entry.get("url") or "").strip()
                if not url:
                    continue
                evidence_items.append({
                    "title": str(title),
                    "url": url,
                    "source_type": src_kind,
                    "snippet": str(snippet),
                    "published": str(published),
                })
        elif isinstance(data, dict) and data:
            ticker_sym = str(data.get("ticker") or "UNKNOWN")
            summary_parts = [
                f"{k}: {v}"
                for k, v in data.items()
                if k not in {"source"} and v is not None
            ]
            evidence_items.append({
                "title": f"{ticker_sym} Financial Snapshot (yfinance)",
                "url": f"https://finance.yahoo.com/quote/{ticker_sym}",
                "source_type": "financials",
                "snippet": "; ".join(summary_parts),
                "published": "",
            })

    return evidence_items


async def execute_research_stream(
    plan: ResearchPlan,
    mcp_client: ResearchMcpClient = research_mcp_client,
    store: ResearchStore = research_store,
) -> AsyncIterator[dict[str, Any]]:
    """Run the approved research plan step-by-step, yielding SSE event dicts."""
    yield {
        "event": "start",
        "session_id": plan.session_id,
        "title": plan.title,
        "total_steps": len(plan.steps),
    }

    total_in = 0
    total_out = 0
    total_cost_usd = 0.0
    model_used = ""
    sources_by_url: dict[str, ResearchSource] = {}
    source_list: list[ResearchSource] = []
    step_results: list[StepResult] = []
    budget_halted = False
    primary_ticker = plan.tickers[0] if plan.tickers else "RESEARCH"

    def register_source(item: dict[str, str]) -> tuple[ResearchSource, bool]:
        url = item["url"]
        if url in sources_by_url:
            return sources_by_url[url], False
        src_obj = ResearchSource(
            id=len(source_list) + 1,
            title=item["title"],
            url=url,
            source_type=item["source_type"],
            snippet=item.get("snippet", ""),
            published=item.get("published", ""),
        )
        sources_by_url[url] = src_obj
        source_list.append(src_obj)
        return src_obj, True

    for step in plan.steps:
        if plan.budget_usd > 0 and total_cost_usd >= plan.budget_usd:
            budget_halted = True
            yield {
                "event": "budget_warning",
                "message": f"Research budget cap (${plan.budget_usd:.2f}) reached; synthesizing gathered findings.",
                "cost_usd": round(total_cost_usd, 6),
            }
            break

        yield {"event": "step_start", "step_id": step.id, "question": step.question}

        evidence = await _gather_step_evidence(step, plan, mcp_client)
        step_source_ids: list[int] = []
        evidence_lines: list[str] = []

        for item in evidence:
            src_obj, is_new = register_source(item)
            if src_obj.id not in step_source_ids:
                step_source_ids.append(src_obj.id)
            if is_new:
                yield {"event": "source_found", "source": src_obj.model_dump()}
            pub_note = f" ({src_obj.published})" if src_obj.published else ""
            evidence_lines.append(
                f"[{src_obj.id}] {src_obj.title}{pub_note} [{src_obj.source_type}]: {src_obj.snippet}"
            )

        if evidence_lines:
            step_prompt = (
                "You are a financial research analyst. Synthesize concise, factual bullet-point notes "
                "answering the sub-question below using ONLY the provided numbered sources. "
                "Cite sources inline as [1], [2], etc. Do not invent numbers or facts.\n\n"
                f"Sub-question: {step.question}\n\n"
                "Retrieved Sources:\n"
                + "\n".join(evidence_lines)
            )
        else:
            step_prompt = (
                "No external sources were retrieved for this step. State briefly what could not be verified "
                f"for the sub-question: {step.question}"
            )

        llm_res = await asyncio.to_thread(
            call_llm,
            step_prompt,
            max_tokens=600,
            temperature=0.2,
            provider_override=plan.provider,
            model_override=plan.model,
        )
        in_tok = int(llm_res.get("input_tokens", 0))
        out_tok = int(llm_res.get("output_tokens", 0))
        model_used = str(llm_res.get("model_used") or model_used)
        step_cost = estimate_tokens_cost_usd(in_tok, out_tok, model_used)
        total_in += in_tok
        total_out += out_tok
        total_cost_usd = round(total_cost_usd + step_cost, 6)
        _safe_log_cost(primary_ticker, in_tok, out_tok, model_used)

        summary_text = str(llm_res.get("text") or "").strip()
        step_results.append(
            StepResult(
                step_id=step.id,
                question=step.question,
                summary=summary_text,
                source_ids=step_source_ids,
                status="completed",
            )
        )
        yield {
            "event": "step_complete",
            "step_id": step.id,
            "summary": summary_text,
            "source_ids": step_source_ids,
            "cost_usd": total_cost_usd,
            "tokens": total_in + total_out,
        }

    yield {"event": "synthesizing"}

    notes_block = "\n\n".join(
        f"### {sr.question}\n{sr.summary}" for sr in step_results
    ) or "No step notes collected."
    refs_block = "\n".join(
        f"[{s.id}] {s.title} - {s.url}" for s in source_list
    ) or "No external references retrieved."

    synth_prompt = (
        "You are a senior institutional financial research analyst. Write a comprehensive, well-structured "
        "Markdown research report answering the user's query based strictly on the verified research notes and sources below.\n"
        "Preserve inline numeric citations like [1], [2]. Include sections:\n"
        "## Executive Summary\n"
        "## Financial Performance & Valuation\n"
        "## Recent News & Regulatory Filings\n"
        "## Risks & Catalysts\n"
        "## Conclusion\n"
        "## References\n\n"
        f"Original Query: {plan.query}\n"
        f"Tickers: {', '.join(plan.tickers) if plan.tickers else 'General Market'}\n\n"
        f"Research Step Notes:\n{notes_block}\n\n"
        f"Available Citations:\n{refs_block}"
    )

    synth_res = await asyncio.to_thread(
        call_llm,
        synth_prompt,
        max_tokens=2000,
        temperature=0.2,
        provider_override=plan.provider,
        model_override=plan.model,
    )
    in_tok = int(synth_res.get("input_tokens", 0))
    out_tok = int(synth_res.get("output_tokens", 0))
    model_used = str(synth_res.get("model_used") or model_used)
    synth_cost = estimate_tokens_cost_usd(in_tok, out_tok, model_used)
    total_in += in_tok
    total_out += out_tok
    total_cost_usd = round(total_cost_usd + synth_cost, 6)
    _safe_log_cost(primary_ticker, in_tok, out_tok, model_used)

    report_markdown = str(synth_res.get("text") or "").strip()

    session = ResearchSession(
        session_id=plan.session_id,
        title=plan.title,
        query=plan.query,
        created_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        status="budget_capped" if budget_halted else "completed",
        plan=plan,
        step_results=step_results,
        sources=source_list,
        report_markdown=report_markdown,
        total_input_tokens=total_in,
        total_output_tokens=total_out,
        estimated_cost_usd=total_cost_usd,
        model_used=model_used,
        followups=[],
    )
    store.save(session)

    yield {"event": "complete", "session": session.model_dump()}


async def answer_followup(
    session_id: str,
    req: ResearchFollowupRequest,
    store: ResearchStore = research_store,
) -> dict[str, Any]:
    """Answer a follow-up question grounded in a saved ResearchSession."""
    session = store.get(session_id)
    if session is None:
        raise KeyError(session_id)

    refs_block = "\n".join(f"[{s.id}] {s.title} ({s.url})" for s in session.sources)
    history_block = "\n".join(
        f"User: {turn.question}\nAnalyst: {turn.answer}" for turn in session.followups[-5:]
    )

    prompt = (
        "You are answering a follow-up question about a completed financial research report.\n"
        "Ground your answer strictly in the report and cited sources below, keeping inline [id] citations.\n\n"
        f"Report Title: {session.title}\n"
        f"Report Content:\n{session.report_markdown}\n\n"
        f"Sources:\n{refs_block}\n\n"
        + (f"Previous Follow-ups:\n{history_block}\n\n" if history_block else "")
        + f"Follow-up Question: {req.question}"
    )

    provider = req.provider or session.plan.provider
    model = req.model or session.plan.model
    llm_res = await asyncio.to_thread(
        call_llm,
        prompt,
        max_tokens=1000,
        temperature=0.2,
        provider_override=provider,
        model_override=model,
    )
    in_tok = int(llm_res.get("input_tokens", 0))
    out_tok = int(llm_res.get("output_tokens", 0))
    model_used = str(llm_res.get("model_used") or session.model_used)
    cost = estimate_tokens_cost_usd(in_tok, out_tok, model_used)

    primary_ticker = session.plan.tickers[0] if session.plan.tickers else "RESEARCH"
    _safe_log_cost(primary_ticker, in_tok, out_tok, model_used)

    answer_text = str(llm_res.get("text") or "").strip()
    turn = FollowupTurn(
        question=req.question,
        answer=answer_text,
        timestamp=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    )
    session.followups.append(turn)
    session.total_input_tokens += in_tok
    session.total_output_tokens += out_tok
    session.estimated_cost_usd = round(session.estimated_cost_usd + cost, 6)
    store.save(session)

    return {
        "session_id": session_id,
        "question": req.question,
        "answer": answer_text,
        "model_used": model_used,
        "cost_usd": cost,
        "total_cost_usd": session.estimated_cost_usd,
    }
