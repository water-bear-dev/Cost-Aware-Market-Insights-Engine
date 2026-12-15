"""File-backed persistence store for Deep Research sessions."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Optional

import structlog

from src.research_agent.models import ResearchSession

logger = structlog.get_logger(__name__)

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class ResearchStore:
    """Stores completed ResearchSession JSON files under base_dir."""

    def __init__(self, base_dir: Path | str = Path("scratch/research_reports")):
        self.base_dir = Path(base_dir)

    def _path_for(self, session_id: str) -> Path:
        if not _SAFE_ID_RE.match(session_id):
            raise ValueError(f"Invalid session_id: {session_id}")
        return self.base_dir / f"{session_id}.json"

    def save(self, session: ResearchSession) -> Path:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        target = self._path_for(session.session_id)
        tmp_path = target.with_suffix(".json.tmp")
        tmp_path.write_text(session.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp_path, target)
        return target

    def get(self, session_id: str) -> Optional[ResearchSession]:
        try:
            target = self._path_for(session_id)
        except ValueError:
            return None
        if not target.exists():
            return None
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            return ResearchSession.model_validate(data)
        except Exception as exc:
            logger.error("Failed to read research session", session_id=session_id, error=str(exc))
            return None

    def list_summaries(self) -> list[dict]:
        if not self.base_dir.exists():
            return []
        summaries: list[dict] = []
        for path in self.base_dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                summaries.append({
                    "session_id": data.get("session_id", path.stem),
                    "title": data.get("title", "Untitled Research"),
                    "query": data.get("query", ""),
                    "created_at": data.get("created_at", ""),
                    "status": data.get("status", "completed"),
                    "source_count": len(data.get("sources") or []),
                    "estimated_cost_usd": float(data.get("estimated_cost_usd", 0.0)),
                    "model_used": data.get("model_used", ""),
                })
            except Exception as exc:
                logger.warning("Skipping corrupt research report file", path=str(path), error=str(exc))
        summaries.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return summaries

    def delete(self, session_id: str) -> bool:
        try:
            target = self._path_for(session_id)
        except ValueError:
            return False
        if not target.exists():
            return False
        target.unlink()
        return True


research_store = ResearchStore()
