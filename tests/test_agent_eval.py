"""Paired workflow comparison and the draft development suite."""

import json
from datetime import date
from pathlib import Path

import pytest

from malamo.agent_eval import run_paired
from malamo.agent_export import EXPORT_VERSION
from malamo.investigation import _compare_metrics
from malamo.research import research
from malamo.sec import FixtureSecSource

ROOT = Path(__file__).resolve().parents[1]
ADAPTIVE = ROOT / "evals" / "proposed" / "adaptive"

pytest.importorskip("google.genai")


def test_paired_smoke_exports_both_arms_in_one_format():
    report = run_paired(ADAPTIVE / "smoke-suite.json", root=ROOT)
    arms = {(e.case_id, e.workflow) for e in report.exports}
    cases = {pair.case_id for pair in report.pairs}
    assert arms == {(c, w) for c in cases for w in ("fixed_plan", "adaptive")}
    assert {e.export_version for e in report.exports} == {EXPORT_VERSION}
    pairs = {pair.case_id: pair for pair in report.pairs}
    assert pairs["pg-segments"].adaptive_tools == 1
    assert pairs["msft-earnings-cash-capex"].adaptive_follow_up
    assert pairs["msft-stock-quote"].adaptive_tools == 0
    assert pairs["msft-stock-quote"].adaptive_stop == "abstained"
    adaptive = next(s for s in report.summaries if s.arm == "adaptive")
    assert adaptive.interrupted == 0 and adaptive.failed == 0
    assert all(e.usage.generation_attempts <= 4 for e in report.exports)


def test_development_suite_figures_match_the_deterministic_calculations():
    suite = json.loads((ADAPTIVE / "development-suite.json").read_text("utf-8"))
    assert 20 <= len(suite["cases"]) <= 30
    recovery = [c for c in suite["cases"] if c.get("recovery_label")]
    assert len(recovery) == 5
    assert {c["category"] for c in suite["cases"]} == {
        "simple_lookup",
        "trend_with_explanation",
        "follow_up_recovery",
        "missing_or_conflicting",
        "out_of_scope",
        "cutoff_period_trap",
    }
    assert not any("independent-retrieval" in c["fixture_dir"] for c in suite["cases"])
    for case in suite["cases"]:
        values = case.get("expected_values", [])
        if not values:
            continue
        source = FixtureSecSource(ROOT / case["fixture_dir"])
        report = research(
            case["company"], source, date.fromisoformat(case["as_of"]), "offline"
        )
        years = {str(year.end): year for year in report.fiscal_years}
        changes = {
            (c.metric, str(c.earlier_end), str(c.later_end)): c.absolute_change
            for c in _compare_metrics(report, [v["metric"] for v in values])
        }
        for value in values:
            if "change" in value:
                key = (
                    value["metric"],
                    value["earlier_period_end"],
                    value["later_period_end"],
                )
                assert changes[key] == value["change"], (case["id"], key)
            else:
                metric = years[value["period_end"]].metrics[value["metric"]]
                assert metric.value == value["value"], case["id"]
