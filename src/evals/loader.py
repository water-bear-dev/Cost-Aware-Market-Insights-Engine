"""JSONL dataset loader, validator, and result serializer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

from pydantic import ValidationError

from src.evals.schema import EvalCase, EvalCaseResult


def load_jsonl_dataset(
    path: Path | str,
    categories: Optional[Iterable[str]] = None,
    tags: Optional[Iterable[str]] = None,
    case_ids: Optional[Iterable[str]] = None,
    target: Optional[str] = None,
) -> list[EvalCase]:
    """Load and validate a JSONL dataset file, applying optional filters."""
    dataset_path = Path(path)
    if not dataset_path.exists():
        raise FileNotFoundError(f"Dataset file not found: {dataset_path}")

    cases: list[EvalCase] = []
    seen_ids: set[str] = set()

    with dataset_path.open("r", encoding="utf-8") as fh:
        for line_num, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            try:
                raw_obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{dataset_path}:{line_num}: invalid JSON: {exc}") from exc

            try:
                case = EvalCase.model_validate(raw_obj)
            except ValidationError as exc:
                raise ValueError(f"{dataset_path}:{line_num}: schema validation failed: {exc}") from exc

            if case.id in seen_ids:
                raise ValueError(f"{dataset_path}:{line_num}: duplicate case id {case.id!r}")
            seen_ids.add(case.id)
            cases.append(case)

    cat_set = {c.strip().lower() for c in categories} if categories else None
    tag_set = {t.strip().lower() for t in tags} if tags else None
    id_set = {cid.strip() for cid in case_ids} if case_ids else None

    filtered: list[EvalCase] = []
    for case in cases:
        if cat_set and case.category.lower() not in cat_set:
            continue
        if tag_set and not ({t.lower() for t in case.tags} & tag_set):
            continue
        if id_set and case.id not in id_set:
            continue
        if target and case.target != target:
            continue
        filtered.append(case)

    return filtered


def validate_dataset_file(path: Path | str) -> list[str]:
    """Validate every record in a JSONL dataset file and return all error strings."""
    dataset_path = Path(path)
    if not dataset_path.exists():
        return [f"Dataset file not found: {dataset_path}"]

    errors: list[str] = []
    seen_ids: set[str] = set()
    record_count = 0

    with dataset_path.open("r", encoding="utf-8") as fh:
        for line_num, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            record_count += 1
            try:
                raw_obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                errors.append(f"{dataset_path}:{line_num}: invalid JSON: {exc}")
                continue
            try:
                case = EvalCase.model_validate(raw_obj)
            except ValidationError as exc:
                errors.append(f"{dataset_path}:{line_num}: schema validation failed: {exc}")
                continue
            if case.id in seen_ids:
                errors.append(f"{dataset_path}:{line_num}: duplicate case id {case.id!r}")
            seen_ids.add(case.id)

    if record_count == 0:
        errors.append(f"{dataset_path}: dataset contains zero eval cases")

    return errors


def save_jsonl_results(results: list[EvalCaseResult], path: Path | str) -> Path:
    """Write EvalCaseResult items to a JSONL file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as fh:
        for item in results:
            fh.write(item.model_dump_json() + "\n")
    return target


def load_jsonl_results(path: Path | str) -> list[EvalCaseResult]:
    """Read EvalCaseResult items from a JSONL file."""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"Results JSONL file not found: {target}")
    results: list[EvalCaseResult] = []
    with target.open("r", encoding="utf-8") as fh:
        for line_num, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                results.append(EvalCaseResult.model_validate_json(stripped))
            except Exception as exc:
                raise ValueError(f"{target}:{line_num}: invalid EvalCaseResult: {exc}") from exc
    return results
