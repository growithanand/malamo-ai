"""Compare hybrid and keyword search inside the research agent.

Both arms answer the same questions from the same recorded SEC filings with
the same model; only the ranking of filing passages differs. The arm that goes
first alternates, and a new pair starts only if the spending limit allows both.
The latest filings are embedded before the first run, so a hybrid search does
not fall back to keyword ranking while it waits for a new filing.

    uv run --locked --env-file .env --extra gemini \
        python scripts/compare_search_in_agent.py --approve-spend

One budget stops a Gemini request before it is sent if its worst-case cost
could pass --max-cost. Embeddings have their own cap, --max-embedding-cost.
Without --approve-spend the script prints the plan and makes no request.

A pair with an interrupted run or a search that fell back to keyword ranking
says more about the connection than about the search, so it is set aside and
counted. Run the script again with --output and the same folder to repeat the
missing pairs. Finished pairs are kept, and earlier spending still counts.
"""

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Any

from malamo.agent import start_run
from malamo.agent_export import RunExport, export_run
from malamo.agent_store import RunStore
from malamo.agent_tools import SemanticSearch
from malamo.embeddings import (
    DEFAULT_PRICE_PER_MILLION_TOKENS,
    EmbeddingBudget,
    EmbeddingCache,
    EmbeddingError,
    EmbeddingInput,
    GeminiEmbedder,
)
from malamo.evidence import Investigation
from malamo.filings import SECTION_LABELS, extract_passages
from malamo.gemini import GeminiBudget, gemini_budget
from malamo.questions import locate_annual_filings
from malamo.report import render_investigation
from malamo.sec import FixtureSecSource

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "cases" / "search-comparison.json"
ARMS = ("keyword", "hybrid")


def grade(case: dict[str, Any], report: Investigation) -> dict[str, Any]:
    """Check one answer against the key. A person still reads the wording."""
    agent = report.agent
    assert agent is not None
    by_id = {record.id: record.text or "" for record in agent.evidence}
    cited = {i for finding in agent.findings for i in finding.evidence_ids}
    answer = " ".join(
        [agent.summary or ""]
        + [f"{finding.text} {finding.quote or ''}" for finding in agent.findings]
    )
    searches = [a for a in agent.actions if a.tool == "filing_search"]
    row: dict[str, Any] = {
        "status": report.status,
        "answerable": case.get("answerable", True),
        "searches": len(searches),
        "search_methods": sorted({a.retrieval for a in searches if a.retrieval}),
        "attempts": agent.usage.generation_attempts,
        "cost_usd": str(agent.usage.estimated_cost_usd or 0),
        "seconds": round(agent.usage.time_used_ms / 1000, 1),
        "removed_findings": len(agent.rejected_findings),
        "stop_reason": agent.stop_reason,
        "disturbed": report.interruption is not None
        or any(a.retrieval == "keyword_fallback" for a in searches),
    }
    if not row["answerable"]:
        row["declined"] = report.status != "complete"
        return row
    wanted = {
        i for i, text in by_id.items() if any(p in text for p in case["passages"])
    }
    first = searches[0].new_evidence_ids if searches else []
    row["passage_found"] = bool(wanted)
    row["passage_found_by_first_search"] = bool(wanted & set(first))
    row["passage_cited"] = bool(wanted & cited)
    row["facts"] = sum(bool(re.search(p, answer, re.I)) for p in case["facts"])
    row["facts_expected"] = len(case["facts"])
    row["answered"] = row["passage_cited"] and row["facts"] == row["facts_expected"]
    return row


def order(repeat: int, index: int) -> tuple[str, ...]:
    """Each arm goes first equally often."""
    return ARMS if (repeat + index) % 2 else ARMS[::-1]


def embed_filings(cases: list[dict], as_of: date, semantic: SemanticSearch) -> None:
    """Embed each company's latest 10-K, where every answer is."""
    done = set()
    for case in cases:
        source = FixtureSecSource(ROOT / case["fixtures"])
        _, filings = locate_annual_filings(case["company"], source, as_of, [])
        url = filings[0].url
        if url not in done:
            done.add(url)
            semantic.embedder.embed(
                [
                    EmbeddingInput("document", p.text, SECTION_LABELS[p.section])
                    for p in extract_passages(source.get_raw(url))
                ]
            )


@dataclass
class Progress:
    """What earlier runs of the script finished and spent, saved as JSON."""

    path: Path
    suite_sha256: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    set_aside: list[dict[str, Any]] = field(default_factory=list)
    spent: Decimal = Decimal(0)
    attempts: int = 0
    embedding_tokens: int = 0

    @classmethod
    def open(cls, path: Path, suite_sha256: str) -> "Progress":
        progress = cls(path, suite_sha256)
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved["suite_sha256"] != suite_sha256:
                raise SystemExit("The questions changed since this comparison began.")
            progress.rows = saved["rows"]
            progress.set_aside = saved["set_aside"]
            progress.spent = Decimal(saved["spent"])
            progress.attempts = saved["attempts"]
            progress.embedding_tokens = saved["embedding_tokens"]
        return progress

    def save(self) -> None:
        data = asdict(self) | {"spent": str(self.spent)}
        del data["path"]
        draft = self.path.with_suffix(".tmp")
        draft.write_text(json.dumps(data, indent=2), encoding="utf-8")
        draft.replace(self.path)

    def has(self, case: str, repeat: int) -> bool:
        return any(r["case"] == case and r["repeat"] == repeat for r in self.rows)


def compare(
    suite: dict[str, Any],
    out: Path,
    progress: Progress,
    semantic: SemanticSearch,
    *,
    repeats: int,
    pair_reserve: Decimal,
    api_key: str,
    max_cost: Decimal,
    max_attempts: int,
    **run_options: Any,
) -> None:
    store = RunStore(out / "runs.sqlite")
    as_of = date.fromisoformat(suite["as_of"])
    earlier, earlier_attempts = progress.spent, progress.attempts
    budget = GeminiBudget(
        max(max_attempts - earlier_attempts, 0), max(max_cost - earlier, Decimal(0))
    )
    failures = 0
    with gemini_budget(budget):
        for repeat in range(1, repeats + 1):
            for index, case in enumerate(suite["cases"]):
                if progress.has(case["id"], repeat):
                    continue
                if progress.spent + pair_reserve > max_cost:
                    print("Stopping: the next pair might not fit the spending limit.")
                    return
                # If the script is killed during the pair, its reserve counts.
                before = progress.spent
                progress.spent = before + pair_reserve
                progress.save()
                pair: list[dict[str, Any]] = []
                for arm in order(repeat, index):
                    name = f"{case['id']}-{arm}-r{repeat}"
                    print(f"Running {name} ...", flush=True)
                    report = start_run(
                        store,
                        case["company"],
                        case["question"],
                        FixtureSecSource(ROOT / case["fixtures"]),
                        as_of,
                        "live",
                        api_key=api_key,
                        case_id=name,
                        semantic=semantic if arm == "hybrid" else None,
                        **run_options,
                    )
                    assert report.agent is not None
                    trace: RunExport = export_run(
                        store, report.agent.run_id, case_id=name
                    )
                    (out / f"{name}.json").write_text(
                        trace.model_dump_json(indent=2), encoding="utf-8"
                    )
                    (out / f"{name}.md").write_text(
                        render_investigation(report), encoding="utf-8"
                    )
                    row = {"case": case["id"], "arm": arm, "repeat": repeat}
                    row |= grade(case, report)
                    pair.append(row)
                    print(f"  {report.status}, {report.agent.stop_reason}", flush=True)
                    if row["disturbed"]:
                        break
                progress.spent = earlier + budget.spent
                progress.attempts = earlier_attempts + len(
                    budget.snapshot()["requests"]  # type: ignore[arg-type]
                )
                if any(row["disturbed"] for row in pair):
                    progress.set_aside += pair
                    failures += 1
                else:
                    progress.rows += pair
                    failures = 0
                progress.save()
                print(f"  total ${progress.spent:.4f}", flush=True)
                if failures == 2:
                    print("Stopping: two pairs in a row were disturbed.")
                    return


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for arm in ARMS:
        mine = [r for r in rows if r["arm"] == arm]
        asked = [r for r in mine if r["answerable"]]
        other = [r for r in mine if not r["answerable"]]
        summary[arm] = {
            "answerable_runs": len(asked),
            **{
                key: sum(r[key] for r in asked)
                for key in (
                    "passage_found_by_first_search",
                    "passage_found",
                    "passage_cited",
                    "answered",
                )
            },
            "unanswerable_runs": len(other),
            "declined": sum(r["declined"] for r in other),
            "searches": sum(r["searches"] for r in mine),
            "median_seconds": median(r["seconds"] for r in mine) if mine else None,
            "cost_usd": str(sum((Decimal(r["cost_usd"]) for r in mine), Decimal(0))),
        }
    answered = {
        (r["case"], r["repeat"], r["arm"]): r["answered"]
        for r in rows
        if r["answerable"]
    }
    pairs = [
        (answered[(case, repeat, "keyword")], answered[(case, repeat, "hybrid")])
        for case, repeat, arm in answered
        if arm == "hybrid" and (case, repeat, "keyword") in answered
    ]
    summary["pairs"] = {
        "both": pairs.count((True, True)),
        "only_hybrid": pairs.count((False, True)),
        "only_keyword": pairs.count((True, False)),
        "neither": pairs.count((False, False)),
    }
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--approve-spend", action="store_true", help="required: makes paid Gemini calls"
    )
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--case", action="append", help="run only these case IDs")
    parser.add_argument("--max-attempts", type=int, default=240)
    parser.add_argument("--max-cost", type=Decimal, default=Decimal("1.60"))
    parser.add_argument("--max-embedding-cost", type=Decimal, default=Decimal("0.35"))
    parser.add_argument(
        "--pair-reserve",
        type=Decimal,
        default=Decimal("0.20"),
        help="stop before a pair of runs unless this much is left",
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    raw = CASES.read_bytes()
    suite = json.loads(raw)
    if args.case:
        suite["cases"] = [c for c in suite["cases"] if c["id"] in args.case]
    runs = len(suite["cases"]) * len(ARMS) * args.repeats
    print(
        f"{len(suite['cases'])} questions, {runs} runs at most. Limits: "
        f"${args.max_cost} for Gemini and ${args.max_embedding_cost} for embeddings."
    )
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not args.approve_spend or not key:
        print(
            "No request sent: pass --approve-spend and set GEMINI_API_KEY.",
            file=sys.stderr,
        )
        return 2

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = args.output or ROOT / "reports" / "search-comparison" / stamp
    out.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(raw).hexdigest()
    progress = Progress.open(out / "progress.json", sha)
    allowed = int(args.max_embedding_cost / DEFAULT_PRICE_PER_MILLION_TOKENS * 10**6)
    embedding_budget = EmbeddingBudget(400, max(allowed - progress.embedding_tokens, 0))
    embedder = GeminiEmbedder(
        key,
        cache=EmbeddingCache(ROOT / "reports" / "embedding-cache"),
        budget=embedding_budget,
        workers=4,
        timeout_seconds=30,
        max_attempts=3,
    )
    semantic = SemanticSearch(embedder, wait_seconds=60)
    earlier_tokens = progress.embedding_tokens
    again = f"Run it again with --output {out} to continue."
    try:
        print("Embedding the filings ...", flush=True)
        embed_filings(suite["cases"], date.fromisoformat(suite["as_of"]), semantic)
        compare(
            suite,
            out,
            progress,
            semantic,
            repeats=args.repeats,
            pair_reserve=args.pair_reserve,
            api_key=key,
            max_cost=args.max_cost,
            max_attempts=args.max_attempts,
        )
    except EmbeddingError as exc:
        print(f"Embedding stopped: {exc} {again}", file=sys.stderr)
        return 1
    finally:
        progress.embedding_tokens = earlier_tokens + embedding_budget.tokens
        progress.save()
    result = {
        "suite_sha256": sha,
        "gemini_requests": progress.attempts,
        "gemini_cost_usd": str(progress.spent),
        "embedding_cost_usd": str(
            progress.embedding_tokens * DEFAULT_PRICE_PER_MILLION_TOKENS / 10**6
        ),
        "set_aside": progress.set_aside,
        "summary": summarize(progress.rows),
        "rows": progress.rows,
    }
    (out / "summary.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"], indent=2))
    print(f"Wrote {out}")
    if len(progress.rows) < runs:
        print(f"{len(progress.rows)} of {runs} runs are finished. {again}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
