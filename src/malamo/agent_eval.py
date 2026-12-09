"""Paired comparison of the fixed-plan and adaptive workflows.

Each case runs both arms on the same frozen SEC snapshot with the same model
name and keyword ranker, and exports both in the shared trace format. The
offline smoke suite replays recorded model replies, so its results show
execution behaviour (tools, attempts, stopping, validation), not answer
quality. A live comparison needs approval, frozen snapshots and the
protocol in docs/evaluation-adaptive.md.
"""

import json
import tempfile
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from statistics import median
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from malamo.agent import WORKFLOW_VERSION, AgentConfig, start_run
from malamo.agent_export import RunExport, export_investigation, export_run
from malamo.agent_store import RunStore
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import investigate
from malamo.sec import FixtureSecSource

SUITE_VERSION = "malamo-adaptive-smoke/1"
Arm = Literal["fixed_plan", "adaptive"]


class RecordedReplies(BaseModel):
    adaptive: list[dict[str, Any]] = Field(default_factory=list)
    plan: dict[str, Any] | None = None
    synthesis: dict[str, Any] | None = None


class SmokeCase(BaseModel):
    id: str
    company: str
    question: str
    fixture_dir: str
    as_of: date
    category: str
    recorded: RecordedReplies
    injected_faults: list[str] = Field(default_factory=list)


class SmokeSuite(BaseModel):
    suite_version: Literal["malamo-adaptive-smoke/1"]
    description: str
    model: str = DEFAULT_MODEL
    cases: list[SmokeCase]


class ArmSummary(BaseModel):
    arm: Arm
    cases: int
    complete: int
    partial: int
    failed: int
    interrupted: int
    generation_attempts: int
    tool_invocations: int
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    input_tokens: int | None
    output_tokens: int | None
    thinking_tokens: int | None
    unknown_usage_runs: int


class PairedOutcome(BaseModel):
    case_id: str
    category: str
    fixed_plan_status: str
    adaptive_status: str
    fixed_plan_tools: int
    adaptive_tools: int
    adaptive_stop: str | None
    adaptive_follow_up: bool


class PairedReport(BaseModel):
    suite_version: str
    note: str
    workflow_versions: dict[str, str]
    pairs: list[PairedOutcome]
    summaries: list[ArmSummary]
    exports: list[RunExport]


def _response(output: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "recorded",
            "object": "interaction",
            "status": "completed",
            "model": DEFAULT_MODEL,
            "steps": [
                {
                    "type": "model_output",
                    "content": [{"type": "text", "text": json.dumps(output)}],
                }
            ],
            "usage": {
                "total_input_tokens": 0,
                "total_output_tokens": 0,
                "total_thought_tokens": 0,
                "total_tokens": 0,
            },
        },
    )


def _replay(choose: Callable[[dict[str, Any]], dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(json.loads(request.content)["input"])
        return _response(choose(payload))

    return httpx.MockTransport(handler)


def _fixed_arm(case: SmokeCase, root: Path, model: str) -> RunExport:
    replies = case.recorded

    def choose(payload: dict[str, Any]) -> dict[str, Any]:
        if "excerpts" in payload:
            return replies.synthesis or {"claims": [], "unanswered": ["No reply."]}
        return replies.plan or {"steps": []}

    source = FixtureSecSource(root / case.fixture_dir)
    started = time.perf_counter()
    report = investigate(
        case.company,
        case.question,
        source,
        case.as_of,
        "live",
        model=model,
        api_key="recorded",
        transport=_replay(choose),
    )
    return export_investigation(
        report,
        case_id=case.id,
        latency_ms=round((time.perf_counter() - started) * 1000, 3),
        injected_faults=case.injected_faults,
        configuration={"model": model, "ranker": "keyword", "review": "off"},
    )


def _adaptive_arm(
    case: SmokeCase, root: Path, model: str, store: RunStore
) -> RunExport:
    queue = list(case.recorded.adaptive)

    def choose(payload: dict[str, Any]) -> dict[str, Any]:
        if queue:
            return queue.pop(0)
        return {
            "action": "abstain",
            "purpose": "No recorded reply remains.",
            "unknowns": ["Recorded replies were exhausted."],
        }

    source = FixtureSecSource(root / case.fixture_dir)
    run_id = start_run(
        store,
        case.company,
        case.question,
        source,
        case.as_of,
        "live",
        model=model,
        api_key="recorded",
        transport=_replay(choose),
        case_id=case.id,
        config=AgentConfig(),
    ).agent.run_id  # type: ignore[union-attr]
    return export_run(store, run_id, injected_faults=case.injected_faults)


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def _summary(arm: Arm, exports: list[RunExport]) -> ArmSummary:
    def total(name: str) -> int | None:
        values = [getattr(e.usage, name) for e in exports]
        return sum(values) if values and None not in values else None

    latencies = [e.usage.latency_ms for e in exports if e.usage.latency_ms is not None]
    return ArmSummary(
        arm=arm,
        cases=len(exports),
        complete=sum(e.status == "complete" for e in exports),
        partial=sum(e.status == "partial" for e in exports),
        failed=sum(e.status == "failed" for e in exports),
        interrupted=sum(e.execution_status == "interrupted" for e in exports),
        generation_attempts=sum(e.usage.generation_attempts for e in exports),
        tool_invocations=sum(e.usage.tool_invocations for e in exports),
        latency_p50_ms=median(latencies) if latencies else None,
        latency_p95_ms=_percentile(latencies, 0.95),
        input_tokens=total("input_tokens"),
        output_tokens=total("output_tokens"),
        thinking_tokens=total("thinking_tokens"),
        unknown_usage_runs=sum(e.usage.usage_unknown for e in exports),
    )


def run_paired(
    suite_path: Path, *, root: Path | None = None, store_path: Path | None = None
) -> PairedReport:
    suite = SmokeSuite.model_validate_json(suite_path.read_bytes())
    root = root or Path.cwd()
    with tempfile.TemporaryDirectory() as scratch:
        store = RunStore(store_path or Path(scratch) / "runs.sqlite")
        fixed, adaptive, pairs = [], [], []
        for case in suite.cases:
            left = _fixed_arm(case, root, suite.model)
            right = _adaptive_arm(case, root, suite.model, store)
            fixed.append(left)
            adaptive.append(right)
            searches = [a for a in right.actions if a.tool == "filing_search"]
            pairs.append(
                PairedOutcome(
                    case_id=case.id,
                    category=case.category,
                    fixed_plan_status=left.status,
                    adaptive_status=right.status,
                    fixed_plan_tools=left.usage.tool_invocations,
                    adaptive_tools=right.usage.tool_invocations,
                    adaptive_stop=right.stop_reason,
                    adaptive_follow_up=any(
                        d.gap_id for d in right.decisions if d.action == "filing_search"
                    )
                    or len(searches) > 1,
                )
            )
    return PairedReport(
        suite_version=suite.suite_version,
        note=(
            "Recorded or mocked model replies: this measures execution behaviour, "
            "not answer quality or real model cost."
        ),
        workflow_versions={"fixed_plan": "fixed-plan-v5", "adaptive": WORKFLOW_VERSION},
        pairs=pairs,
        summaries=[_summary("fixed_plan", fixed), _summary("adaptive", adaptive)],
        exports=fixed + adaptive,
    )
