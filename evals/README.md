# Chatbot & Deep Research Evaluation Framework

A JSONL-driven evaluation harness for the Research Lab chatbot (`/api/v1/chat`) and Deep Research agent (`/api/v1/research/*`).

## Datasets
- `evals/datasets/chatbot_eval.jsonl` — 18 test cases covering all 5 Research Lab teams (`investment`, `quant`, `crypto`, `macro`, `risk`), direct Q&A, cross-entity isolation, ASX tickers, ambiguous routing guardrails, and `mock_fallback` resilience.
- `evals/datasets/deep_research_eval.jsonl` — 5 test cases covering Deep Research planning, execution, and `[n]` citation checks.

## JSONL Schema
Each line is a single JSON object matching `src.evals.schema.EvalCase`:

```json
{
  "id": "aapl_investment",
  "target": "chat",
  "category": "investment",
  "tags": ["us", "equity"],
  "team": "investment",
  "query": "Provide an investment committee thesis on AAPL for the US market",
  "tickers": ["AAPL"],
  "expected": {
    "expect_swarm": true,
    "must_mention": ["AAPL", "Apple"],
    "must_mention_any": [],
    "must_not_mention": ["Sony"],
    "forbid_placeholders": true,
    "min_length": 40,
    "max_latency_ms": null,
    "require_citations": false,
    "rubric": null
  },
  "offline_mock": {
    "router_should_run": true,
    "router_variables": {"target": "AAPL", "market": "US"},
    "mcp_status": "success",
    "mcp_payload": {"final_report": "..."}
  }
}
```

## CLI Usage

Validate datasets without running models:
```bash
python -m src.evals.runner --dataset evals/datasets/chatbot_eval.jsonl --validate-only
python -m src.evals.runner --dataset evals/datasets/deep_research_eval.jsonl --validate-only
```

Run offline deterministic suite (CI-safe, no external network or LLM required):
```bash
python -m src.evals.runner --dataset evals/datasets/chatbot_eval.jsonl --mode offline --min-pass-rate 1.0
```

Run live against configured LLM + MCP containers (in-process ASGI):
```bash
python -m src.evals.runner --dataset evals/datasets/chatbot_eval.jsonl --mode live --judge
```

Run against a running server over HTTP and compare against a baseline run:
```bash
python -m src.evals.runner \
  --dataset evals/datasets/chatbot_eval.jsonl \
  --mode http \
  --base-url http://localhost:8000 \
  --judge \
  --compare evals/runs/<baseline_run_id>/results.jsonl \
  --min-pass-rate 0.85
```

Filter by category, tag, or case ID:
```bash
python -m src.evals.runner --dataset evals/datasets/chatbot_eval.jsonl --category groundedness --tag edge_case
```

## Output Artifacts
Each run writes a timestamped folder under `evals/runs/<run_id>/`:
- `results.jsonl` — per-case scores, check breakdown, latency, cost, and response text
- `summary.json` — aggregate pass rate, average/p95 latency, category & check rollups
- `report.md` — human-readable summary, failures list, and baseline regression diff (when `--compare` is set)
