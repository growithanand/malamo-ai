"""Run the adaptive investigation with live Gemini on a few realistic cases.

SEC documents come from frozen fixtures, so only Gemini calls are live and
billed. Spending is capped before every outbound request: one GeminiBudget
covers all runs, and immediately before each physical send (retries included)
it refuses the request if the request count would pass --max-attempts or the
request's worst-case cost (its output cap, which includes thinking) could push
the estimated spend past --max-cost. Reported usage, including thinking
tokens, then replaces the worst-case reservation. Each run also keeps its own
attempt, tool and time limits.

    GEMINI_API_KEY=... uv run --locked --extra gemini python \
        scripts/live_adaptive_eval.py --approve-spend --repeats 2

Writes one trace per run and a summary to reports/live-adaptive/<timestamp>/.
"""

import argparse
import json
import os
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from malamo.agent import EMBEDDING_REQUEST_LIMIT, start_run
from malamo.agent_export import export_run
from malamo.agent_store import RunStore
from malamo.agent_tools import SemanticSearch
from malamo.embeddings import (
    DEFAULT_PRICE_PER_MILLION_TOKENS,
    EmbeddingBudget,
    EmbeddingCache,
    GeminiEmbedder,
)
from malamo.gemini import GeminiBudget, gemini_budget
from malamo.report import render_investigation
from malamo.sec import FixtureSecSource

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "proposed" / "adaptive" / "live-cases.json"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--approve-spend", action="store_true", help="required: makes paid Gemini calls"
    )
    parser.add_argument(
        "--repeats", type=int, default=1, help="runs per case (default 1)"
    )
    parser.add_argument("--case", action="append", help="run only these case IDs")
    parser.add_argument(
        "--max-attempts", type=int, default=40, help="total Gemini attempts ceiling"
    )
    parser.add_argument(
        "--max-cost",
        type=Decimal,
        default=Decimal("2.00"),
        help="estimated USD ceiling",
    )
    parser.add_argument(
        "--retrieval",
        choices=["hybrid", "keyword"],
        default="hybrid",
        help="filing search ranking: hybrid (H1, as in the application) or keyword",
    )
    parser.add_argument(
        "--max-embedding-cost",
        type=Decimal,
        default=Decimal("0.10"),
        help="estimated embedding spend cap in USD, checked before each request",
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not args.approve_spend or not key:
        print(
            "Refusing to run: pass --approve-spend and set GEMINI_API_KEY.",
            file=sys.stderr,
        )
        return 2
    suite = json.loads(CASES.read_text(encoding="utf-8"))
    cases = [c for c in suite["cases"] if not args.case or c["id"] in args.case]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = args.output or ROOT / "reports" / "live-adaptive" / stamp
    out.mkdir(parents=True, exist_ok=True)
    store = RunStore(out / "runs.sqlite")
    as_of = date.fromisoformat(suite["as_of"])

    budget = GeminiBudget(args.max_attempts, args.max_cost)
    semantic = None
    if args.retrieval == "hybrid":
        tokens = int(args.max_embedding_cost / DEFAULT_PRICE_PER_MILLION_TOKENS * 10**6)
        semantic = SemanticSearch(
            GeminiEmbedder(
                key,
                cache=EmbeddingCache(ROOT / "reports" / "embedding-cache"),
                budget=EmbeddingBudget(EMBEDDING_REQUEST_LIMIT, tokens),
                workers=4,
                timeout_seconds=20,
                max_attempts=2,
            )
        )
    rows = []
    with gemini_budget(budget):
        for repeat in range(1, args.repeats + 1):
            for case in cases:
                used = budget.snapshot()
                if (
                    used["attempted"] >= args.max_attempts
                    or budget.spent >= args.max_cost
                ):
                    break
                name = f"{case['id']}-r{repeat}"
                print(f"Running {name} ...", flush=True)
                report = start_run(
                    store,
                    case["company"],
                    case["question"],
                    FixtureSecSource(ROOT / case["fixtures"]),
                    as_of,
                    "live",
                    api_key=key,
                    case_id=name,
                    semantic=semantic,
                )
                trace = export_run(store, report.agent.run_id, case_id=name)
                (out / f"{name}.json").write_text(
                    trace.model_dump_json(indent=2), encoding="utf-8"
                )
                (out / f"{name}.md").write_text(
                    render_investigation(report), encoding="utf-8"
                )
                usage = report.agent.usage
                rows.append((name, case, report))
                print(
                    f"  {report.status}, {report.agent.stop_reason}; {usage.tool_invocations} tools, "
                    f"{usage.generation_attempts} attempts, ${usage.estimated_cost_usd or 0:.4f}, "
                    f"{usage.time_used_ms / 1000:.1f}s; total {budget.snapshot()['attempted']} "
                    f"requests, ${budget.spent:.4f}"
                )
    attempts, cost = budget.snapshot()["attempted"], budget.spent
    embedding = semantic.embedder.usage if semantic else None
    embedding_cost = (
        embedding.estimated_tokens * DEFAULT_PRICE_PER_MILLION_TOKENS / 10**6
        if embedding
        else Decimal(0)
    )
    (out / "budget.json").write_text(
        json.dumps(
            {
                **budget.snapshot(),
                "retrieval": args.retrieval,
                "embedding_requests": embedding.requests if embedding else 0,
                "embedding_cache_hits": embedding.cache_hits if embedding else 0,
                "embedding_estimated_tokens": embedding.estimated_tokens
                if embedding
                else 0,
                "embedding_estimated_cost_usd": str(round(embedding_cost, 4)),
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    retrieval = f"Retrieval: {args.retrieval}."
    if embedding:
        retrieval = (
            f"Retrieval: hybrid; {embedding.requests} embedding requests, "
            f"{embedding.cache_hits} cache hits, estimated ${embedding_cost:.4f}."
        )
    lines = [
        f"# Live adaptive evaluation {stamp}",
        "",
        f"Total: {len(rows)} runs, {attempts} Gemini attempts, estimated ${cost:.4f}. "
        + retrieval,
        "",
        "| Run | Category | Status | Stop | Tools | Attempts | Cost (USD) | Seconds |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, case, report in rows:
        u = report.agent.usage
        lines.append(
            f"| {name} | {case['category']} | {report.status} | {report.agent.stop_reason} | "
            f"{u.tool_invocations} | {u.generation_attempts} | {u.estimated_cost_usd or 0:.4f} | "
            f"{u.time_used_ms / 1000:.1f} |"
        )
    for name, case, report in rows:
        agent = report.agent
        lines += [
            "",
            f"## {name}",
            "",
            f"**Question:** {case['question']}",
            f"**Look for:** {case['look_for']}",
            "",
        ]
        lines += [
            f"- Action {a.action_id}: {a.tool} {json.dumps(a.arguments)} -> {a.outcome}"
            + (f" ({a.retrieval})" if a.retrieval else "")
            for a in agent.actions
        ]
        lines += [f"- Finding ({f.kind}): {f.text}" for f in agent.findings]
        lines += [f"- Part {p.part}: {p.status}" for p in agent.parts]
        lines += [f"- Note: {n}" for n in report.notes]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out / 'summary.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
