"""The questions, the grader and an offline rehearsal of the search comparison."""

import importlib.util
import json
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from agent_mocks import Policy, evidence
from test_agent_hybrid import HashEmbedder

pytest.importorskip("google.genai")

from malamo.agent_tools import SemanticSearch
from malamo.filings import extract_passages
from malamo.questions import locate_annual_filings
from malamo.sec import FixtureSecSource

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "compare_search_in_agent", ROOT / "scripts" / "compare_search_in_agent.py"
)
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)

SUITE = json.loads(runner.CASES.read_text(encoding="utf-8"))
CASES = {case["id"]: case for case in SUITE["cases"]}


def test_every_answer_is_in_the_latest_filing():
    for case in SUITE["cases"]:
        assert "independent-retrieval" not in case["fixtures"]
        if not case.get("answerable", True):
            continue
        source = FixtureSecSource(ROOT / case["fixtures"])
        as_of = date.fromisoformat(SUITE["as_of"])
        _, filings = locate_annual_filings(case["company"], source, as_of, [])
        text = [p.text for p in extract_passages(source.get_raw(filings[0].url))]
        for passage in case["passages"]:
            assert any(passage in t for t in text), (case["id"], passage)


def rehearse(tmp_path, case_id, decide, *, cost="1", repeats=1, embedder=None):
    """Run the comparison; a second call continues the first."""
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    suite = SUITE | {"cases": [CASES[case_id]]}
    progress = runner.Progress.open(out / "progress.json", "suite")
    runner.compare(
        suite,
        out,
        progress,
        SemanticSearch(embedder or HashEmbedder()),
        repeats=repeats,
        pair_reserve=Decimal("0.20"),
        api_key="test-key",
        max_cost=Decimal(cost),
        max_attempts=40,
        transport=Policy(decide).transport(),
        sleep=lambda s: None,
    )
    return progress


def quote_the_answer(payload, turn):
    found = [
        e
        for e in evidence(payload, "filing_passage")
        if "second fiscal quarter" in (e.get("text") or "")
    ]
    if not found:
        return {
            "action": "filing_search",
            "purpose": "Find the seasonal pattern.",
            "query": "highest volume of sales fiscal quarter spring selling season",
        }
    quote = (
        "we have realized the highest volume of sales during our second fiscal "
        "quarter (May, June, and July) and the lowest volume of sales during our "
        "fourth fiscal quarter (November, December, and January)"
    )
    return {
        "action": "finish",
        "purpose": "Answer.",
        "findings": [
            {
                "kind": "management_explanation",
                "text": f"Lowe's says {quote}.",
                "quote": quote,
                "part": "Busiest and quietest months",
                "evidence_ids": [found[0]["id"]],
            }
        ],
    }


def test_both_arms_run_on_the_same_question_and_differ_only_in_search(tmp_path):
    rows = rehearse(tmp_path, "lowes-busiest-months", quote_the_answer, repeats=2).rows
    assert Counter(r["arm"] for r in rows) == {"keyword": 2, "hybrid": 2}
    assert rows[0]["arm"] != rows[2]["arm"]
    for row in rows:
        assert row["search_methods"] == [row["arm"]]
    keyword = next(r for r in rows if r["arm"] == "keyword")
    assert keyword["passage_found_by_first_search"] and keyword["answered"], keyword
    assert len(list((tmp_path / "out").glob("*-r1.md"))) == 2


def test_no_pair_starts_without_room_for_both_runs(tmp_path):
    progress = rehearse(tmp_path, "lowes-busiest-months", quote_the_answer, cost="0.10")
    assert progress.rows == [] and progress.attempts == 0


def test_a_disturbed_pair_is_set_aside_and_repeated(tmp_path):
    def offline(payload, turn):
        return httpx.ConnectError("The connection was lost.")

    first = rehearse(tmp_path, "lowes-busiest-months", offline)
    assert first.rows == [] and first.set_aside and first.spent > 0

    second = rehearse(tmp_path, "lowes-busiest-months", quote_the_answer)
    assert {r["arm"] for r in second.rows} == {"keyword", "hybrid"}
    assert second.set_aside == first.set_aside
    assert second.spent > first.spent and second.attempts > first.attempts

    third = rehearse(tmp_path, "lowes-busiest-months", offline)
    assert third.rows == second.rows and third.attempts == second.attempts


def test_a_search_without_embeddings_disturbs_the_pair(tmp_path):
    progress = rehearse(
        tmp_path,
        "lowes-busiest-months",
        quote_the_answer,
        embedder=HashEmbedder(fail=True),
    )
    assert progress.rows == []
    assert progress.set_aside[-1]["search_methods"] == ["keyword_fallback"]


def test_changed_questions_cannot_continue_an_earlier_comparison(tmp_path):
    runner.Progress(tmp_path / "progress.json", "old").save()
    with pytest.raises(SystemExit):
        runner.Progress.open(tmp_path / "progress.json", "new")


def test_an_unanswerable_question_counts_as_declined(tmp_path):
    def abstain(payload, turn):
        return {"action": "abstain", "purpose": "Stop.", "unknowns": ["lost parcels"]}

    rows = rehearse(tmp_path, "fedex-lost-parcels", abstain).rows
    assert [r["declined"] for r in rows] == [True, True]
    summary = runner.summarize(rows)
    assert summary["hybrid"]["declined"] == summary["keyword"]["declined"] == 1


def test_summary_counts_each_pair_once():
    def row(case, arm, answered):
        return {
            "case": case,
            "arm": arm,
            "repeat": 1,
            "answerable": True,
            "answered": answered,
            "passage_found": True,
            "passage_found_by_first_search": True,
            "passage_cited": answered,
            "searches": 1,
            "search_methods": [arm],
            "seconds": 5.0,
            "cost_usd": "0.01",
        }

    summary = runner.summarize(
        [
            row("a", "keyword", False),
            row("a", "hybrid", True),
            row("b", "hybrid", True),
            row("b", "keyword", True),
        ]
    )
    assert summary["pairs"] == {
        "both": 1,
        "only_hybrid": 1,
        "only_keyword": 0,
        "neither": 0,
    }


def test_nothing_is_sent_without_approval(monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    assert runner.main([]) == 2
    assert "No request sent" in capsys.readouterr().err
