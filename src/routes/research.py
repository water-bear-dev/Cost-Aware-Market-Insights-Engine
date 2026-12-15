"""FastAPI routes for the Deep Research Agent."""

from __future__ import annotations

import io
import json

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
import structlog

from src.research_agent.engine import (
    answer_followup,
    execute_research_stream,
    generate_research_plan,
)
from src.research_agent.models import (
    ResearchExecuteRequest,
    ResearchFollowupRequest,
    ResearchPlan,
    ResearchPlanRequest,
)
from src.research_agent.store import research_store

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/research", tags=["research"])


@router.post("/plan", response_model=ResearchPlan)
async def create_research_plan(body: ResearchPlanRequest):
    """Generate an editable multi-step research plan."""
    if not body.query.strip():
        raise HTTPException(status_code=400, detail="Research query cannot be empty.")
    return await generate_research_plan(body)


@router.post("/execute")
async def execute_research(body: ResearchExecuteRequest):
    """Execute an approved research plan and stream progress via Server-Sent Events."""
    if not body.plan.steps:
        raise HTTPException(status_code=400, detail="Research plan must include at least one step.")

    async def _event_generator():
        try:
            async for event in execute_research_stream(body.plan, store=research_store):
                yield f"data: {json.dumps(event)}\n\n"
        except Exception as exc:
            logger.error("Research execution stream failed", error=str(exc), exc_info=True)
            yield f"data: {json.dumps({'event': 'error', 'message': str(exc)})}\n\n"

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{session_id}/followup")
async def post_followup(session_id: str, body: ResearchFollowupRequest):
    """Ask a grounded follow-up question against a completed research report."""
    if not body.question.strip():
        raise HTTPException(status_code=400, detail="Follow-up question cannot be empty.")
    try:
        return await answer_followup(session_id, body, store=research_store)
    except KeyError:
        raise HTTPException(status_code=404, detail="Research session not found.")


@router.get("/reports")
async def list_reports():
    """List saved research report summaries."""
    return {"reports": research_store.list_summaries()}


@router.get("/reports/{session_id}")
async def get_report(session_id: str):
    """Fetch a full saved research session."""
    session = research_store.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Research session not found.")
    return session


@router.get("/reports/{session_id}/export")
async def export_report(session_id: str):
    """Download a saved research report as a Markdown file."""
    session = research_store.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Research session not found.")
    buf = io.BytesIO(session.report_markdown.encode("utf-8"))
    return StreamingResponse(
        buf,
        media_type="text/markdown",
        headers={"Content-Disposition": f"attachment; filename=research_{session_id}.md"},
    )


@router.delete("/reports/{session_id}")
async def delete_report(session_id: str):
    """Delete a saved research report."""
    deleted = research_store.delete(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Research session not found.")
    return {"status": "deleted", "session_id": session_id}
