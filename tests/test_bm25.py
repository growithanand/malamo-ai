import importlib.util
import json
import math
from datetime import date
from pathlib import Path

import pytest

from malamo.bm25 import Bm25Index
from malamo.evaluation import EvaluationError
from malamo.evidence import FilingPassage, Issuer
from malamo.filings import (
    _terms,
    _tokens,
    rank_passages,
    rank_passages_bm25,
    retrieval_method,
    use_retrieval_method,
)
from malamo.retrieval_compare import (
    RetrieverComparison,
    compare_retrievers,
    render_comparison,
)
from malamo.retrieval_eval import (
    _ADDED_CASE_FIELDS,
    DEVELOPMENT_SUITE,
    RetrievalReport,
    _sha256,
    compare_reports,
    evaluate_retrieval,
    quality_view,
)
from malamo.retrieval_trace import FilingRetrieval, record_retrieval

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "evals/results/retrieval-baseline.json"
URL = "https://www.sec.gov/Archives/edgar/data/1/acme-10k.htm"
ISSUER = Issuer(ticker="ACME", cik=1, name="Acme Corp")


def passage(number: int, text: str, section: str = "management_discussion"):
    return FilingPassage(id=f"P{number}", section=section, url=URL, text=text)


def spec(name: str):
    return next(item for item in DEVELOPMENT_SUITE if item.name == name)


# The scoring function -------------------------------------------------------


def test_scores_match_the_published_formula():
    documents = [["cash", "flow", "cash"], ["cash", "margin"], ["margin"]]
    index = Bm25Index.build(documents, k1=1.2, b=0.75)
    average = 2.0
    idf_cash = math.log(1 + (3 - 2 + 0.5) / (2 + 0.5))
    idf_flow = math.log(1 + (3 - 1 + 0.5) / (1 + 0.5))
    norm = 1.2 * (1 - 0.75 + 0.75 * 3 / average)
    expected = idf_cash * 2 * 2.2 / (2 + norm) + idf_flow * 1 * 2.2 / (1 + norm)
    assert index.score(0, ["cash", "flow"]) == pytest.approx(expected)
    assert index.idf("cash") == pytest.approx(idf_cash)


def test_idf_stays_positive_and_rewards_rare_terms():
    index = Bm25Index.build([["risk", "cyber"], ["risk"], ["risk"]])
    assert index.idf("risk") > 0
    assert index.idf("cyber") > index.idf("risk")
    assert index.idf("absent") > index.idf("cyber")


def test_length_normalisation_and_term_saturation():
    short, long = ["tariff", "risk"], ["tariff", "risk"] + ["filler"] * 18
    index = Bm25Index.build([short, long])
    assert index.score(0, ["tariff"]) > index.score(1, ["tariff"])
    flat = Bm25Index.build([short, long], b=0)
    assert flat.score(0, ["tariff"]) == pytest.approx(flat.score(1, ["tariff"]))
    binary = Bm25Index.build([["tariff"], ["tariff"] * 5], k1=0)
    assert binary.score(0, ["tariff"]) == pytest.approx(binary.score(1, ["tariff"]))
    saturating = Bm25Index.build([["tariff"], ["tariff"] * 5, ["other"]])
    gain = saturating.score(1, ["tariff"]) / saturating.score(0, ["tariff"])
    assert 1 < gain < 5


@pytest.mark.parametrize(
    "documents, query",
    [([], ["cash"]), ([["cash"]], []), ([[], []], ["cash"]), ([["cash"]], ["debt"])],
)
def test_empty_corpus_query_or_no_match_ranks_nothing(documents, query):
    assert Bm25Index.build(documents).rank(query) == []


def test_ranking_is_deterministic_with_ties_in_corpus_order():
    documents = [["debt"], ["equity"], ["debt"], ["debt", "debt", "debt"]]
    index = Bm25Index.build(documents)
    first = index.rank(["debt", "debt"])
    assert first == index.rank(["debt"]) == Bm25Index.build(documents).rank(["debt"])
    assert [position for position, _ in first] == [3, 0, 2]
    assert first[1][1] == first[2][1]


@pytest.mark.parametrize("values", [{"k1": -0.1}, {"b": 1.5}, {"b": -0.1}])
def test_invalid_parameters_are_rejected(values):
    with pytest.raises(ValueError):
        Bm25Index.build([["cash"]], **values)


# The passage ranker ---------------------------------------------------------


def test_tokens_use_the_same_normalisation_as_the_keyword_ranker():
    text = (
        "Our 401(k) contributions and operating cash flows increased; "
        "the Company's businesses process payments across 200+ countries."
    )
    tokens = _tokens(text)
    assert set(tokens) == _terms(text)
    assert "401" in tokens and "contribution" in tokens and "process" in tokens
    # The shared plural rule only drops a final "s": a known limitation that both
    # rankers inherit, so "businesses" does not match "business".
    assert "businesse" in tokens and "business" not in tokens
    # No stemming: "cash from operations" shares no term with "operating cash".
    assert _tokens("operations") == ["operation"] and "operation" not in tokens


def test_bm25_has_no_overlap_cutoff():
    passages = [
        passage(1, "Tariffs on imported steel increased our cost of sales."),
        passage(2, "Our board oversees enterprise risk management programs."),
    ]
    question = "How did tariffs, freight surcharges and labor shortages affect margins?"
    assert rank_passages(passages, question, ISSUER) == []
    assert rank_passages_bm25(passages, question, ISSUER) == [passages[0]]


def test_exact_financial_terms_outrank_partial_matches():
    passages = [
        passage(1, "Cash and cash equivalents were held in money market funds."),
        passage(2, "We define free cash flow as operating cash flow less capex."),
        passage(3, "Free shipping promotions lowered our gross margin."),
    ]
    ranked = rank_passages_bm25(
        passages, "How does Acme define free cash flow?", ISSUER
    )
    assert ranked[0] == passages[1]


def test_issuer_names_and_requested_sections_constrain_the_search():
    passages = [
        passage(1, "Acme Corp Acme Corp Acme Corp annual overview.", "business"),
        passage(2, "Cybersecurity incidents could disrupt operations.", "risk_factors"),
        passage(3, "Cybersecurity spending rose in the year.", "management_discussion"),
    ]
    assert rank_passages_bm25(passages, "What is Acme Corp?", ISSUER) == []
    ranked = rank_passages_bm25(
        passages, "What do the Risk Factors say about cybersecurity?", ISSUER
    )
    assert ranked == [passages[1]]


def test_bm25_ranker_traces_exclusions_and_returns_at_most_four():
    passages = [
        passage(n, f"Revenue grew in region {n} due to pricing.") for n in range(6)
    ]
    passages.append(passage(9, "Our board oversees enterprise risk management."))
    with record_retrieval() as trace:
        trace.current = FilingRetrieval(
            accession="A",
            filing_url=URL,
            period_end=date(2024, 12, 31),
            question="q",
            evidence_question="q",
            passages=passages,
            extraction_ns=0,
        )
        selected = rank_passages_bm25(passages, "What drove revenue growth?", ISSUER)
    assert len(selected) == 4
    [attempt] = trace.current.attempts
    assert attempt.selected == [item.id for item in selected]
    assert attempt.excluded == {"P9": "non_positive_score"}
    assert len(attempt.ranked) == 6


def test_keyword_stays_the_default_and_the_selector_resets():
    passages = [passage(1, "Cloud subscription revenue increased on cloud demand.")]
    question = "What drove cloud subscription revenue?"
    assert retrieval_method() == "keyword"
    default = rank_passages(passages, question, ISSUER)
    with use_retrieval_method("keyword"):
        assert rank_passages(passages, question, ISSUER) == default
    with pytest.raises(RuntimeError), use_retrieval_method("bm25"):
        assert retrieval_method() == "bm25"
        raise RuntimeError
    assert retrieval_method() == "keyword"
    with pytest.raises(ValueError), use_retrieval_method("hybrid"):  # type: ignore[arg-type]
        pass


# The benchmark --------------------------------------------------------------


def test_keyword_run_still_reproduces_the_saved_baseline_cases():
    saved = RetrievalReport.model_validate_json(BASELINE.read_bytes())
    assert saved.retriever == "keyword"
    report = evaluate_retrieval(ROOT, [spec("research-holdout")])
    expected = {
        case.case_id: case.model_dump(mode="json", exclude=_ADDED_CASE_FIELDS)
        for case in saved.cases
        if case.dataset == "research-holdout"
    }
    actual = {
        case.case_id: case.model_dump(mode="json", exclude=_ADDED_CASE_FIELDS)
        for case in report.cases
    }
    assert actual == expected


def test_added_metrics_stay_out_of_the_regression_check():
    view = json.dumps(
        quality_view(RetrievalReport.model_validate_json(BASELINE.read_bytes()))
    )
    assert "recall_at_1" not in view and "matched_at_1" not in view


def test_bm25_benchmark_is_reproducible_and_isolated_to_each_filing():
    suite = [spec("research-holdout"), spec("full-filing-holdout")]
    first = evaluate_retrieval(ROOT, suite, retriever="bm25")
    second = evaluate_retrieval(ROOT, suite, retriever="bm25")
    assert first.retriever == "bm25"
    assert compare_reports(first, second) == []
    keyword = evaluate_retrieval(ROOT, suite)
    comparison = compare_retrievers(keyword, first)
    # Same plans, filings and periods: only the ranking may differ.
    assert comparison.plan_divergences == []
    assert sum(comparison.query_changes.values()) == comparison.scopes[0].filing_queries
    assert "Plan divergences: 0" in render_comparison(comparison)
    for case in first.cases:
        for query in case.filing_queries:
            assert query.matched_at_1 is not None
            assert query.matched_at_1 <= query.matched


def test_comparison_refuses_reports_from_different_datasets():
    keyword = evaluate_retrieval(ROOT, [spec("research-holdout")])
    other = evaluate_retrieval(ROOT, [spec("full-filing-holdout")])
    with pytest.raises(EvaluationError):
        compare_retrievers(keyword, other)
    same = compare_retrievers(keyword, keyword)
    assert same.query_changes["improved"] == same.query_changes["regressed"] == 0


def test_comparison_script_never_replaces_experiment_records(capsys):
    path = ROOT / "scripts" / "compare_retrievers.py"
    module_spec = importlib.util.spec_from_file_location("compare_retrievers", path)
    script = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(script)
    with pytest.raises(SystemExit):
        script.main(["--record", "2026-12-08-lexical-baseline"])
    assert "immutable" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        script.main(["--record", "../escape"])


BM25_RECORDS = {
    "2026-12-08-bm25.json": (
        "19f3f9900877746e8a857e69459a190f46449ebd7af363ff5f4b4eae6da1c38a"
    ),
    "2026-12-08-bm25-comparison.json": (
        "f62dc2d8ac6f5aa73d1f521833a425f2614ca5f2e6028ae7f5184c6cfb9ec965"
    ),
}


def test_first_bm25_experiment_is_preserved():
    # Historical records for ADR 0007. Write a new record instead of editing these.
    folder = ROOT / "evals/results/retrieval-experiments"
    for name, digest in BM25_RECORDS.items():
        assert _sha256(folder / name) == digest
    report = RetrievalReport.model_validate_json(
        (folder / "2026-12-08-bm25.json").read_bytes()
    )
    assert report.retriever == "bm25"
    comparison = RetrieverComparison.model_validate_json(
        (folder / "2026-12-08-bm25-comparison.json").read_bytes()
    )
    assert comparison.plan_divergences == []
    assert comparison.query_changes == {"improved": 7, "regressed": 20, "unchanged": 48}
