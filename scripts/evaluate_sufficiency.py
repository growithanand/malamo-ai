"""Protocol for the experimental evidence-sufficiency check on H1 retrieval.

Arms, all on the same H1 (keyword + dense RRF) retrieval and rules planning:

  R  current offline completion: retrieved passages make a step complete.
  C  current live completion: production synthesis (filing-answer-v7).
  S  proposed: the same synthesis request with per-part sufficiency, and a
     report is complete only when the evidence is classified as sufficient.

The default --dry-run makes no model request and no embedding request. It
checks that both policies show identical evidence for every case, records arm
R, and prints the request count, token estimate and cost bound for C and S.

--live runs C and S with Gemini. It refuses to start without --approved and an
explicit --max-requests, and it is not part of any test.
"""

import argparse
import json
import os
import sys
from decimal import Decimal
from pathlib import Path

from malamo.embeddings import (
    DEFAULT_DIMENSIONS,
    DEFAULT_EMBEDDING_MODEL,
    EmbeddingBudget,
    EmbeddingCache,
    EmbeddingError,
    GeminiEmbedder,
    use_embedder,
)
from malamo.filings import use_retrieval_method
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import investigate, rule_plan, summary_evidence
from malamo.retrieval_eval import DEVELOPMENT_SUITE, load_suite
from malamo.sec import FixtureSecSource
from malamo.synthesis import (
    _CAPABILITY_INSTRUCTIONS,
    _INSTRUCTIONS,
    _SUFFICIENCY_INSTRUCTIONS,
    COMPARISON_OUTPUT_TOKENS,
    MAX_OUTPUT_TOKENS,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE = ROOT / ".cache" / "embeddings"
RETRIEVER = "hybrid_keyword_dense"
# Gemini 4 Hydrogen standard paid text rates used by malamo.gemini.
INPUT_PRICE, OUTPUT_PRICE = Decimal("1.50"), Decimal("7.50")

# Expected classification of the evidence H1 retrieves, from the benchmark
# annotations. "not_sufficient" accepts partial or insufficient.
CASES = {
    # The five unanswerable questions that H1 currently marks complete.
    "research-benchmark:microsoft-unanswered": "insufficient",
    "research-benchmark:apple-unsupported-satellite-feature": "insufficient",
    "research-holdout:caterpillar-unsupported-fuel-cells": "insufficient",
    "full-filing-holdout:nvidia-unsupported-geforce-warranty": "insufficient",
    "full-filing-holdout:union-pacific-unsupported-locomotive-equipment": (
        "insufficient"
    ),
    # Positive controls where H1 retrieves every annotated passage.
    # Dense-only recoveries: evidence that paraphrases the question.
    "research-holdout:apple-hardware-categories": "sufficient",
    "research-holdout:costco-warehouse-and-online-sales-at-cutoff": "sufficient",
    "full-filing-holdout:home-depot-pro-customers-at-cutoff": "sufficient",
    # Lexical-only recoveries.
    "investor-release:pg-reportable-segments": "sufficient",
    "investor-release:pg-net-earnings-explanation": "sufficient",
    # Multi-part and two-filing questions.
    "adk-review-holdout:oracle-multicloud-customer-and-business-risk": "sufficient",
    "full-filing-holdout:nvidia-china-export-disclosures": "sufficient",
    "gemini-first-run:cisco-security-splunk-comparison": "sufficient",
    # Answerable, but planning never searched a needed filing, so the shown
    # evidence cannot answer the whole question. Union Pacific was routed to the
    # financial-data tool only and has no filing passages: the policy does not
    # apply, no request is made, and it stays complete in every arm.
    "research-holdout:microsoft-competition-wording": "not_sufficient",
    "full-filing-holdout:union-pacific-company-defined-free-cash-flow": (
        "not_sufficient"
    ),
    "adk-review-holdout:visa-value-added-service-portfolios": "not_sufficient",
}
ACCEPTANCE = [
    "S marks none of the 5 unanswerable cases complete, and labels at least 4 of "
    "them insufficient.",
    "S marks neither assessable planning-miss case (Microsoft, Visa) complete. "
    "Union Pacific free cash flow is reported as outside the mechanism's scope.",
    "S labels all 3 dense-only (paraphrase) controls sufficient, in every repeat.",
    "S labels at least 7 of the 8 positive controls sufficient, and completes at "
    "least as many positive controls as C minus one.",
    "S's evidence IDs and citations equal R's and C's for every case (no ranking or "
    "provenance change); every S claim passes citation validation.",
    "Labels agree between repeats for at least 13 of the 15 assessed cases; "
    "disagreements are "
    "reported, not averaged away.",
    "Unsupported answers are judged by reading S and C claims for the 5 negatives; "
    "sufficiency labels are not evidence of answer correctness.",
]


def _cases():
    wanted = dict(CASES)
    for spec, _, cases in load_suite(ROOT, DEVELOPMENT_SUITE):
        source = FixtureSecSource(ROOT / spec.fixtures)
        for case, as_of in cases:
            if wanted.pop(f"{spec.name}:{case.id}", None) is not None:
                yield f"{spec.name}:{case.id}", case, as_of, source
    if wanted:
        raise SystemExit(f"Protocol cases not found: {sorted(wanted)}")


def _evidence(report):
    passages, filings = summary_evidence(report)
    return passages, filings, [(p.id, p.url, p.section) for p in passages]


def _estimate(question, passages, filings):
    excerpts = [
        {
            "id": p.id,
            "text": p.text,
            "period_end": filings[p.id].period_end.isoformat(),
            "section": p.section,
        }
        for p in passages
    ]
    payload = json.dumps({"question": question, "excerpts": excerpts})
    comparison = len({f.accession for f in filings.values()}) > 1
    base = len(_INSTRUCTIONS) + (len(_CAPABILITY_INSTRUCTIONS) if comparison else 0)
    # About four characters per token for English text; reported as an estimate.
    current = (base + len(payload)) // 4
    proposed = current + len(_SUFFICIENCY_INSTRUCTIONS) // 4
    cap = COMPARISON_OUTPUT_TOKENS if comparison else MAX_OUTPUT_TOKENS
    return current, proposed, cap


def _run(case, as_of, source, policy, **live):
    return investigate(
        case.company,
        case.question,
        source,
        as_of,
        "offline",
        plan_override=rule_plan(case.question),
        evidence_policy=policy,
        **live,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--approved", action="store_true")
    parser.add_argument("--max-requests", type=int)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.live and not (args.approved and args.max_requests):
        parser.error("--live needs --approved and --max-requests.")

    embedder = GeminiEmbedder(
        "cache-only-no-requests",
        model=DEFAULT_EMBEDDING_MODEL,
        dimensions=DEFAULT_DIMENSIONS,
        cache=EmbeddingCache.from_environment(DEFAULT_CACHE),
        budget=EmbeddingBudget(0, 0),
    )
    rows, totals = [], {"requests": 0, "current": 0, "proposed": 0, "cap": 0}
    key = os.environ.get("GEMINI_API_KEY", "") if args.live else ""
    if args.live and not key:
        parser.error("--live needs GEMINI_API_KEY.")
    requests = 0
    try:
        with use_embedder(embedder), use_retrieval_method(RETRIEVER):
            for name, case, as_of, source in _cases():
                retrieval = _run(case, as_of, source, "retrieval")
                assessed = _run(case, as_of, source, "assessed")
                passages, filings, ids = _evidence(retrieval)
                if _evidence(assessed)[2] != ids:
                    raise SystemExit(f"{name}: the policies showed different evidence.")
                current, proposed, cap = _estimate(case.question, passages, filings)
                row = {
                    "case": name,
                    "question": case.question,
                    "expected": CASES[name],
                    "evidence_ids": [i for i, _, _ in ids],
                    "R_status": retrieval.status,
                    "offline_assessed_status": assessed.status,
                    "offline_assessed_sufficiency": assessed.evidence_sufficiency,
                    "estimated_input_tokens": {"C": current, "S": proposed},
                }
                if passages:
                    totals["requests"] += 2 * args.repeats
                    totals["current"] += current * args.repeats
                    totals["proposed"] += proposed * args.repeats
                    totals["cap"] += 2 * cap * args.repeats
                if args.live and passages:
                    row["runs"] = []
                    for repeat in range(args.repeats):
                        for arm, policy in (("C", "retrieval"), ("S", "assessed")):
                            if requests >= args.max_requests:
                                raise SystemExit("Stopped at the request limit.")
                            report = _run(
                                case,
                                as_of,
                                source,
                                policy,
                                model=DEFAULT_MODEL,
                                api_key=key,
                                synthesize=True,
                                allow_gemini_with_fixtures=True,
                                retry_synthesis_on_503=False,
                            )
                            synthesis = report.synthesis
                            requests += (
                                (synthesis.request_attempts or 1) if synthesis else 0
                            )
                            row["runs"].append(
                                {
                                    "repeat": repeat,
                                    "arm": arm,
                                    "status": report.status,
                                    "evidence_ids": _evidence(report)[2] == ids,
                                    "synthesis": synthesis.model_dump(mode="json")
                                    if synthesis
                                    else None,
                                    "sufficiency": report.evidence_sufficiency,
                                    "notes": report.notes,
                                }
                            )
                rows.append(row)
    except EmbeddingError as exc:
        print(
            f"Stopped: a required embedding is missing from the cache. {exc}",
            file=sys.stderr,
        )
        return 2
    if embedder.usage.requests or embedder.usage.attempts:
        print("Stopped: the embedder attempted a request.", file=sys.stderr)
        return 2

    input_cost = (totals["current"] + totals["proposed"]) * INPUT_PRICE / 1_000_000
    output_bound = totals["cap"] * OUTPUT_PRICE / 1_000_000
    plan = {
        "retriever": RETRIEVER,
        "model": DEFAULT_MODEL,
        "repeats": args.repeats,
        "synthesis_requests": totals["requests"],
        "estimated_input_tokens": totals["current"] + totals["proposed"],
        "output_token_cap": totals["cap"],
        "estimated_input_cost_usd": str(round(input_cost, 4)),
        "output_cost_bound_usd": str(round(output_bound, 4)),
        "acceptance": ACCEPTANCE,
        "live": args.live,
        "cases": rows,
    }
    text = json.dumps(plan, indent=2)
    if args.out:
        if args.out.exists():
            parser.error(f"{args.out} exists; records are not overwritten.")
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
