"""Baseline vs. candidate evaluation run comparison."""

from __future__ import annotations

from typing import Any

from src.evals.schema import EvalCaseResult


def compare_runs(
    baseline: list[EvalCaseResult],
    current: list[EvalCaseResult],
) -> dict[str, Any]:
    """Compare a candidate run against a baseline run and summarize regressions/improvements."""
    base_map = {r.case_id: r for r in baseline}
    curr_map = {r.case_id: r for r in current}

    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    unchanged_count = 0

    for cid, curr in curr_map.items():
        if cid not in base_map:
            continue
        base = base_map[cid]
        if (base.passed and not curr.passed) or (curr.score < base.score - 1e-6 and not curr.passed):
            regressions.append({
                "case_id": cid,
                "category": curr.category,
                "baseline_passed": base.passed,
                "current_passed": curr.passed,
                "baseline_score": base.score,
                "current_score": curr.score,
                "failed_checks": [c.name for c in curr.checks if not c.passed],
            })
        elif (not base.passed and curr.passed) or (curr.score > base.score + 1e-6 and curr.passed):
            improvements.append({
                "case_id": cid,
                "category": curr.category,
                "baseline_passed": base.passed,
                "current_passed": curr.passed,
                "baseline_score": base.score,
                "current_score": curr.score,
            })
        else:
            unchanged_count += 1

    new_cases = sorted(set(curr_map) - set(base_map))
    removed_cases = sorted(set(base_map) - set(curr_map))

    def _agg(items: list[EvalCaseResult]) -> tuple[float, float, float, float]:
        if not items:
            return 0.0, 0.0, 0.0, 0.0
        n = len(items)
        pass_rate = sum(1 for x in items if x.passed) / n
        avg_score = sum(x.score for x in items) / n
        avg_lat = sum(x.latency_ms for x in items) / n
        total_cost = sum(x.estimated_cost_usd for x in items)
        return pass_rate, avg_score, avg_lat, total_cost

    b_pr, b_sc, b_lat, b_cost = _agg(baseline)
    c_pr, c_sc, c_lat, c_cost = _agg(current)

    return {
        "baseline_count": len(baseline),
        "current_count": len(current),
        "pass_rate_delta": round(c_pr - b_pr, 4),
        "avg_score_delta": round(c_sc - b_sc, 4),
        "avg_latency_ms_delta": round(c_lat - b_lat, 2),
        "cost_delta_usd": round(c_cost - b_cost, 6),
        "unchanged_count": unchanged_count,
        "new_cases": new_cases,
        "removed_cases": removed_cases,
        "regressions": regressions,
        "improvements": improvements,
    }


def format_comparison_markdown(diff: dict[str, Any]) -> str:
    """Format a comparison diff dictionary as Markdown."""
    lines = [
        "## Baseline Comparison",
        "",
        f"- **Pass Rate Delta**: {diff['pass_rate_delta']:+.1%}",
        f"- **Average Score Delta**: {diff['avg_score_delta']:+.4f}",
        f"- **Average Latency Delta**: {diff['avg_latency_ms_delta']:+.1f} ms",
        f"- **Cost Delta**: ${diff['cost_delta_usd']:+.6f}",
        f"- **Regressions**: {len(diff['regressions'])}",
        f"- **Improvements**: {len(diff['improvements'])}",
    ]

    if diff["regressions"]:
        lines.extend(["", "### Regressions", "", "| Case ID | Category | Baseline | Current | Failed Checks |", "|---|---|---|---|---|"])
        for reg in diff["regressions"]:
            failed = ", ".join(reg["failed_checks"]) or "error"
            lines.append(
                f"| `{reg['case_id']}` | {reg['category']} | {reg['baseline_score']:.2f} | {reg['current_score']:.2f} | {failed} |"
            )

    if diff["improvements"]:
        lines.extend(["", "### Improvements", "", "| Case ID | Category | Baseline | Current |", "|---|---|---|---|"])
        for imp in diff["improvements"]:
            lines.append(
                f"| `{imp['case_id']}` | {imp['category']} | {imp['baseline_score']:.2f} | {imp['current_score']:.2f} |"
            )

    return "\n".join(lines)
