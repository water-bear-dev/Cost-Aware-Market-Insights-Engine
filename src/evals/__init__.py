"""JSONL Chatbot Evaluation Framework."""

from src.evals.compare import compare_runs, format_comparison_markdown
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
    EvalExpectation,
    EvalRunSummary,
    JudgeResult,
    OfflineMockSpec,
)

__all__ = [
    "CheckResult",
    "EvalCase",
    "EvalCaseResult",
    "EvalExpectation",
    "EvalRunSummary",
    "JudgeResult",
    "OfflineMockSpec",
    "compare_runs",
    "format_comparison_markdown",
    "load_jsonl_dataset",
    "load_jsonl_results",
    "run_eval",
    "save_jsonl_results",
    "validate_dataset_file",
]


def __getattr__(name: str):
    if name == "run_eval":
        from src.evals.runner import run_eval
        return run_eval
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
