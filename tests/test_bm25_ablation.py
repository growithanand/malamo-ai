import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from malamo.evidence import FilingPassage, Issuer
from malamo.filings import (
    _BM25_CONFIGURATIONS,
    RETRIEVAL_METHODS,
    _added_terms,
    _plan_query,
    rank_passages,
    rank_passages_bm25,
    retrieval_method,
    use_retrieval_method,
)
from malamo.retrieval_eval import (
    _ADDED_CASE_FIELDS,
    DEVELOPMENT_SUITE,
    RetrievalReport,
    _sha256,
    evaluate_retrieval,
)
from malamo.retrieval_trace import FilingRetrieval, record_retrieval

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS = ROOT / "evals/results/retrieval-experiments"
URL = "https://www.sec.gov/Archives/edgar/data/1/acme-10k.htm"
ISSUER = Issuer(ticker="ACME", cik=1, name="Acme Corp")


def passage(number: int, text: str, section: str = "management_discussion"):
    return FilingPassage(id=f"P{number}", section=section, url=URL, text=text)


def ids(passages):
    return [item.id for item in passages]


def traced(method, passages, question, **options):
    record = FilingRetrieval(
        accession="0000000001-25-000001",
        filing_url=URL,
        period_end=date(2024, 12, 31),
        question=question,
        evidence_question=question,
        passages=passages,
        extraction_ns=0,
    )
    with record_retrieval() as trace, use_retrieval_method(method):
        trace.current = record
        selected = rank_passages(passages, question, ISSUER, **options)
    return selected, record.attempts[-1]


def test_configurations_are_opt_in_and_named_consistently():
    assert retrieval_method() == "keyword"
    assert set(RETRIEVAL_METHODS) == {
        "keyword",
        "dense",
        "hybrid_keyword_dense",
        "hybrid_bm25f_dense",
        *_BM25_CONFIGURATIONS,
    }
    assert _BM25_CONFIGURATIONS["bm25"] == (False, False, False)
    with pytest.raises(ValueError):
        rank_passages_bm25([], "q", ISSUER, boosts=True)


def test_plain_configuration_is_the_existing_bm25_path():
    passages = [
        passage(1, "Cloud revenue grew on strong cloud demand."),
        passage(2, "Cloud costs rose."),
        passage(3, "Our board oversees risk."),
    ]
    question = "What drove cloud revenue?"
    with use_retrieval_method("bm25"):
        selected = rank_passages(passages, question, ISSUER, preferred={"P3"})
    # Priority for attributed explanations is a domain rule: plain BM25 ignores it.
    assert ids(selected) == ids(rank_passages_bm25(passages, question, ISSUER))
    assert ids(selected) == ["P1", "P2"]


def test_domain_rules_add_topic_sections_and_priority_without_score_boosts():
    passages = [
        passage(1, "Revenue from products and services grew.", "management_discussion"),
        passage(2, "We sell products and services to consumers.", "business"),
        passage(3, "Revenue grew because demand rose.", "management_discussion"),
    ]
    question = "What drove revenue growth?"
    plain, _ = traced("bm25", passages, question, preferred={"P3"})
    rules, attempt = traced("bm25_rules", passages, question, preferred={"P3"})
    assert ids(rules)[0] == "P3" and attempt.ranked[0].preferred
    assert ids(plain)[0] == "P1"
    topic, attempt = traced(
        "bm25_rules", passages, "What are Acme's business segments?"
    )
    assert attempt.sections == ["business"]
    assert {"P1", "P3"} <= set(attempt.excluded)


def test_overlap_filter_alone_has_no_domain_waivers():
    passages = [
        passage(1, "Cloud subscription revenue rose on renewals."),
        passage(2, "Cloud adoption rose."),
    ]
    question = "What drove cloud subscription revenue renewals?"
    _, attempt = traced("bm25_overlap", passages, question)
    assert attempt.minimum_overlap == 2
    assert attempt.excluded == {"P2": "overlap_cutoff"}
    # Preferred passages bypass the filter only with the domain rules.
    _, attempt = traced("bm25_overlap", passages, question, preferred={"P2"})
    assert attempt.excluded == {"P2": "overlap_cutoff"}
    _, attempt = traced("bm25_rules_overlap", passages, question, preferred={"P2"})
    assert "P2" not in attempt.excluded and attempt.ranked[0].passage_id == "P2"


def test_financing_terms_are_credited_once_as_tokens():
    passages = [passage(1, "We financed the purchase with commercial paper.")]
    question = "How did Acme fund the acquisition?"
    plan = _plan_query(question, ISSUER, None, None)
    assert {"fund", "financ"} <= plan.query
    assert _added_terms(passages[0], plan) == {"fund", "financ"}
    assert ids(rank_passages_bm25(passages, question, ISSUER)) == []
    assert ids(rank_passages_bm25(passages, question, ISSUER, rules=True)) == ["P1"]


def test_boosts_reuse_the_keyword_adjustments():
    passages = [
        passage(1, "We sell software and services.", "business"),
        passage(2, "Our business is diversified.", "business"),
    ]
    question = "What does Acme do?"
    assert _plan_query(question, ISSUER, None, None).query == set()
    # Broad words are dropped from topic questions, so BM25 has no query terms:
    # without the keyword ranker's topic boost nothing scores above zero.
    _, attempt = traced("bm25_rules_overlap", passages, question)
    assert attempt.ranked == []
    selected, attempt = traced("bm25_rules_overlap_boosts", passages, question)
    assert ids(selected) and all(item.score > 0 for item in attempt.ranked)


def test_rules_configuration_reproduces_its_recorded_cases():
    spec = next(item for item in DEVELOPMENT_SUITE if item.name == "research-holdout")
    rerun = evaluate_retrieval(ROOT, [spec], retriever="bm25_rules_overlap")
    saved = RetrievalReport.model_validate_json(
        (EXPERIMENTS / "2026-12-09-bm25-ablation-E.json").read_bytes()
    )

    def view(cases):
        return [
            case.model_dump(mode="json", exclude=_ADDED_CASE_FIELDS) for case in cases
        ]

    assert view(rerun.cases) == view(
        [case for case in saved.cases if case.dataset == "research-holdout"]
    )


ABLATION_RECORDS = {
    "2026-12-09-bm25-ablation.json": (
        "c480bda033c0e480bc007f23e545ac67f79d7b623f2f584238114aa2d865e53d"
    ),
    "2026-12-09-bm25-ablation-C.json": (
        "3a53697fd0aa556dc13245eee96547bd61b2e2b555f1aec6c31d3ce22eab2832"
    ),
    "2026-12-09-bm25-ablation-D.json": (
        "fd3e2f7d3b3eb94cc4fd1cf04316c671fdcaf1114caff74729bf9c5291580b2c"
    ),
    "2026-12-09-bm25-ablation-E.json": (
        "88d330d8f67c6c87695182c41838454bafc76ab6b731a9cd4ddeb8b21cfb1ae2"
    ),
    "2026-12-09-bm25-ablation-F.json": (
        "90679a6d349eaec0ef085e6cc3bb044f5345eff793288afd9e10ff3fda8b87db"
    ),
}


def test_ablation_records_are_preserved_and_consistent():
    # Records for ADR 0008. Write a new record instead of editing these.
    for name, digest in ABLATION_RECORDS.items():
        assert _sha256(EXPERIMENTS / name) == digest
    summary = json.loads((EXPERIMENTS / "2026-12-09-bm25-ablation.json").read_text())
    assert summary["bm25"] == {"k1": 1.2, "b": 0.75}
    assert all(pair["summary"]["plan_divergences"] == 0 for pair in summary["pairs"])
    baseline = RetrievalReport.model_validate_json(
        (ROOT / "evals/results/retrieval-baseline.json").read_bytes()
    )
    plain = RetrievalReport.model_validate_json(
        (EXPERIMENTS / "2026-12-08-bm25.json").read_bytes()
    )
    configs = summary["configurations"]
    for letter, report in (("A", baseline), ("B", plain)):
        assert (
            configs[letter]["scopes"]["full_filings"]["recall_at_k"]
            == report.metrics["full_filings"].recall_at_k
        )
    for letter in "CDEF":
        report = RetrievalReport.model_validate_json(
            (EXPERIMENTS / f"2026-12-09-bm25-ablation-{letter}.json").read_bytes()
        )
        assert report.retriever == configs[letter]["retriever"]
        assert report.metrics["all"].model_dump() == {
            **report.metrics["all"].model_dump(),
            **{
                name: value
                for name, value in configs[letter]["scopes"]["all"].items()
                if name in report.metrics["all"].model_dump()
            },
        }


def test_ablation_script_never_replaces_records(capsys):
    path = ROOT / "scripts" / "bm25_ablation.py"
    module_spec = importlib.util.spec_from_file_location("bm25_ablation", path)
    script = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(script)
    with pytest.raises(SystemExit):
        script.main(["--record", "2026-12-09-bm25-ablation"])
    assert "immutable" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        script.main(["--record", "../escape"])
