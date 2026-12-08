import hashlib
import importlib.util
import json
import socket
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from malamo import questions
from malamo.evaluation import ExpectedPassage
from malamo.evidence import Filing, FilingPassage, Issuer
from malamo.filings import rank_passages
from malamo.retrieval_eval import (
    DEVELOPMENT_SUITE,
    DatasetSpec,
    RetrievalReport,
    _sha256,
    attribute_stage,
    compare_reports,
    evaluate_retrieval,
    implementation_fingerprint,
    load_suite,
    quality_view,
    score_filing_query,
    unique_annotations,
)
from malamo.retrieval_trace import (
    FilingRetrieval,
    RankedPassage,
    RankingAttempt,
    active_trace,
    record_retrieval,
)

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENT = (
    ROOT / "evals/results/retrieval-experiments/2026-12-08-lexical-baseline.json"
)
EXPERIMENT_SHA256 = "cd2161f586aa5cca964b998fe8f5e02a255c234288074218372ccfb9deedcee8"
ACCESSION = "0000000001-25-000001"
URL = "https://www.sec.gov/Archives/edgar/data/1/acme-10k.htm"
ISSUER = Issuer(ticker="ACME", cik=1, name="Acme Corp")
FILING = Filing(
    accession=ACCESSION,
    form="10-K",
    filed_on=date(2025, 2, 1),
    period_end=date(2024, 12, 31),
    url=URL,
)


def passage(number: int, text: str, section: str = "management_discussion"):
    return FilingPassage(id=f"P{number}", section=section, url=URL, text=text)


def expected(contains: str, section: str = "management_discussion"):
    return ExpectedPassage(accession=ACCESSION, section=section, contains=contains)


PASSAGES = [
    passage(1, "Cloud subscription revenue increased due to higher cloud demand."),
    passage(2, "Cloud weather patterns affected several distribution centers."),
    passage(3, "Our board of directors oversees enterprise risk management."),
]
QUESTION = "What drove cloud subscription revenue?"


def record(**values) -> FilingRetrieval:
    defaults = dict(
        accession=ACCESSION,
        filing_url=URL,
        period_end=FILING.period_end,
        question=QUESTION,
        evidence_question=QUESTION,
        passages=PASSAGES,
        extraction_ns=1,
        after_price_filter=["P1", "P2", "P3"],
        after_section_filter=["P1", "P2", "P3"],
    )
    defaults.update(values)
    return FilingRetrieval(**defaults)


def attempt(ranked: list[str], excluded=None, role="original") -> RankingAttempt:
    return RankingAttempt(
        query=QUESTION,
        minimum_overlap=2,
        sections=[],
        ranked=[RankedPassage(item, 1.0, 2, False) for item in ranked],
        excluded=excluded or {},
        selected=ranked[:4],
        elapsed_ns=1,
        role=role,
    )


def test_tracing_records_cutoff_without_changing_the_ranking():
    untraced = rank_passages(PASSAGES, QUESTION, ISSUER)
    with record_retrieval() as trace:
        trace.current = record()
        traced = rank_passages(PASSAGES, QUESTION, ISSUER)
    assert traced == untraced == [PASSAGES[0]]
    [ranking] = trace.current.attempts
    assert ranking.selected == ["P1"]
    assert ranking.excluded == {"P2": "overlap_cutoff", "P3": "overlap_cutoff"}
    assert active_trace() is None


def test_review_filing_traces_the_original_and_fallback_queries(monkeypatch):
    monkeypatch.setattr(questions, "extract_passages", lambda document: PASSAGES)
    document = SimpleNamespace(source="fixture")

    def review():
        return questions.review_filing(
            FILING,
            "Which zebra crossings were repainted?",
            ISSUER,
            source=None,
            sources=[],
            document=document,
            fallback_question=QUESTION,
        )

    untraced = review()
    with record_retrieval() as trace:
        traced = review()
    assert traced == untraced
    assert [p.id for p in traced.passages] == ["P1"]
    [filing] = trace.filings
    assert [a.role for a in filing.attempts] == ["original", "retry"]
    assert filing.attempts[0].selected == []
    assert filing.final_attempt is filing.attempts[1]
    assert filing.selected == ["P1"]
    assert trace.current is None


def test_scoring_counts_each_annotation_and_passage_once():
    retrieved = [
        passage(4, "Unrelated text about leases and real estate commitments."),
        passage(1, "Cloud revenue grew. Subscription revenue grew."),
        passage(5, "Cloud revenue grew again in the fourth quarter."),
    ]
    annotations = [
        expected("cloud revenue grew"),
        expected("Cloud revenue grew"),  # A repeated annotation.
        expected("subscription revenue grew"),
        expected("not retrieved anywhere"),
    ]
    assert len(unique_annotations(annotations)) == 3
    matched, relevant, recall, precision, rr, rr_full, shared = score_filing_query(
        ACCESSION, URL, retrieved, annotations
    )
    assert matched == 2
    assert relevant == 2
    assert recall == pytest.approx(2 / 3)
    assert precision == pytest.approx(2 / 4)
    assert rr == pytest.approx(1 / 2)
    assert rr_full == rr
    assert shared == 1


def test_scoring_uses_the_full_ranking_beyond_k():
    ranking = [
        passage(n, f"Filler passage number {n} with no match.") for n in range(6)
    ]
    ranking.append(passage(9, "Cloud revenue grew."))
    *_, rr, rr_full, _ = score_filing_query(
        ACCESSION,
        URL,
        ranking[:4],
        [expected("cloud revenue grew")],
        full_ranking=ranking,
    )
    assert rr == 0
    assert rr_full == pytest.approx(1 / 7)


@pytest.mark.parametrize(
    ("values", "stage", "detail"),
    [
        ({"passages": [PASSAGES[1]]}, "extraction", "No extracted passage"),
        (
            {"passages": [passage(1, "Cloud demand.", section="business")]},
            "extraction",
            "another section",
        ),
        ({"price_filter": True, "after_price_filter": []}, "pre_filter", "Price"),
        ({"after_section_filter": ["P2"]}, "pre_filter", "Requested-section"),
        (
            {"attempts": [attempt(["P2"], {"P1": "section_filter"})]},
            "pre_filter",
            "topic-section",
        ),
        (
            {"attempts": [attempt(["P2"], {"P1": "overlap_cutoff"})]},
            "cutoff",
            "fewer than 2",
        ),
        (
            {"attempts": [attempt(["P2"], {"P1": "non_positive_score"})]},
            "cutoff",
            "not positive",
        ),
        (
            {"attempts": [attempt(["P2", "P3", "P4", "P5", "P1"])]},
            "ranking",
            None,
        ),
        (
            {"price_fallback": True, "selected": ["P2"]},
            "ranking",
            "price-filtered",
        ),
    ],
)
def test_stage_attribution_finds_the_first_loss(values, stage, detail):
    outcome = attribute_stage(record(**values), expected("cloud demand"), set(), set())
    assert outcome.stage == stage
    if detail is None:
        assert outcome.best_rank == 5
    else:
        assert detail in outcome.detail


def test_stage_attribution_separates_downstream_selection():
    traced = record(attempts=[attempt(["P1"], role="retry")], selected=["P1"])
    item = expected("cloud demand")
    kept = attribute_stage(traced, item, {(ACCESSION, PASSAGES[0].text)}, {ACCESSION})
    assert (kept.stage, kept.best_rank, kept.detail) == (
        "selected_for_summary",
        1,
        "Retry query",
    )
    budget = attribute_stage(traced, item, set(), {ACCESSION})
    assert (budget.stage, budget.detail) == ("downstream_selection", "Evidence budget")
    period = attribute_stage(traced, item, set(), set())
    assert (period.stage, period.detail) == ("downstream_selection", "Period filter")


def test_suite_reads_both_formats_and_skips_repeated_questions(tmp_path):
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    (fixtures / "manifest.json").write_text("{}")
    case = {"company": "ACME", "question": "What does Acme sell?"}
    annotation = {"accession": ACCESSION, "section": "business", "contains": "rockets"}
    (tmp_path / "a.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "as_of": "2025-11-01",
                "cases": [
                    {
                        **case,
                        "id": "sell",
                        "tools": ["ask"],
                        "status": "complete",
                        "passages": [annotation],
                    },
                    {
                        "id": "figures",
                        "company": "ACME",
                        "question": "Revenue?",
                        "tools": ["research"],
                        "status": "complete",
                    },
                ],
            }
        )
    )
    (tmp_path / "b.json").write_text(
        json.dumps(
            {
                "as_of": "2025-11-01",
                "cases": [
                    {
                        **case,
                        "question": "What does ACME sell",
                        "id": "repeat",
                        "kind": "commentary",
                        "expected": "Rockets.",
                        "sources": [],
                    },
                    {
                        "id": "gap",
                        "company": "ACME",
                        "question": "Price of a rocket?",
                        "kind": "missing",
                        "expected": "None.",
                        "sources": [],
                        "expect_no_passages": True,
                    },
                ],
            }
        )
    )
    specs = [
        DatasetSpec("a", "a.json", "fixtures", "excerpt"),
        DatasetSpec("b", "b.json", "fixtures", "full"),
    ]
    (_, first, used_a), (_, second, used_b) = load_suite(tmp_path, specs)
    assert [case.id for case, _ in used_a] == ["sell"]
    assert first.skipped_unannotated == ["figures"]
    assert second.skipped_duplicates == ["repeat (repeats a:sell)"]
    assert [case.id for case, _ in used_b] == ["gap"]
    assert (second.answerable, second.negative) == (0, 1)
    assert (
        first.cases_sha256
        == hashlib.sha256((tmp_path / "a.json").read_bytes()).hexdigest()
    )


def test_development_suite_skips_the_repeated_smoke_cases():
    loaded = {provenance.name: provenance for _, provenance, _ in load_suite(ROOT)}
    smoke = loaded["investigations"]
    assert len(smoke.skipped_duplicates) == smoke.cases_total == 5
    assert smoke.answerable == smoke.negative == 0


def test_offline_report_attributes_known_failures(monkeypatch):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("The retrieval benchmark tried to connect to the network.")

    def unexpected_model_call(*args, **kwargs):
        pytest.fail("The retrieval benchmark called a model.")

    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    monkeypatch.setattr("malamo.investigation.request_json", unexpected_model_call)
    spec = next(s for s in DEVELOPMENT_SUITE if s.name == "research-holdout")
    report = evaluate_retrieval(ROOT, [spec])

    stages = {
        (case.case_id, outcome.accession): outcome
        for case in report.cases
        for outcome in case.expected
    }
    hardware = stages[("apple-hardware-categories", "0000320193-25-000079")]
    assert hardware.stage == "cutoff"
    competition = stages[("microsoft-competition-wording", "0000950170-24-087843")]
    assert competition.stage == "not_searched"
    assert "searched 0000950170-25-100235 instead" in competition.detail
    assert report.metrics["all"].filing_queries == 4
    assert report.negatives.cases == 1
    assert report.negatives.returned_passages == 0
    [dataset] = report.datasets
    assert dataset.cases_sha256 == _sha256(ROOT / spec.cases)
    sources = report.implementation.source_sha256
    assert "src/malamo/filings.py" in sources
    assert report.implementation.fingerprint == implementation_fingerprint(sources)

    copy = RetrievalReport.model_validate_json(report.model_dump_json())
    copy.cases[0].latency.total_ms += 1000
    assert compare_reports(copy, report) == []
    copy.cases[0].expected[0].stage = "ranking"
    assert compare_reports(copy, report) == [
        f"case research-holdout:{copy.cases[0].case_id} changed"
    ]
    assert "latency" not in json.dumps(quality_view(report))


def test_script_check_passes_against_its_own_baseline(tmp_path, capsys):
    path = ROOT / "scripts" / "evaluate_retrieval.py"
    module_spec = importlib.util.spec_from_file_location("evaluate_retrieval", path)
    script = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(script)
    baseline = tmp_path / "baseline.json"
    args = ["--dataset", "research-holdout"]
    assert script.main([*args, "--output", str(baseline)]) == 0
    assert script.main([*args, "--check", str(baseline)]) == 0
    saved = json.loads(baseline.read_text())
    saved["metrics"]["all"]["recall_at_k"] = 1.0
    baseline.write_text(json.dumps(saved))
    assert script.main([*args, "--check", str(baseline)]) == 1
    assert "metrics changed" in capsys.readouterr().err


def test_provenance_hashes_ignore_line_endings(tmp_path):
    unix, windows = tmp_path / "unix.py", tmp_path / "windows.py"
    unix.write_bytes(b"a = 1\nb = 2\n")
    windows.write_bytes(b"a = 1\r\nb = 2\r\n")
    assert _sha256(unix) == _sha256(windows)
    first = implementation_fingerprint({"a.py": "1", "b.py": "2"})
    assert first == implementation_fingerprint({"b.py": "2", "a.py": "1"})
    assert first != implementation_fingerprint({"a.py": "1", "b.py": "3"})


def test_script_protects_saved_reports(tmp_path, capsys):
    path = ROOT / "scripts" / "evaluate_retrieval.py"
    module_spec = importlib.util.spec_from_file_location("evaluate_retrieval", path)
    script = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(script)
    existing = tmp_path / "report.json"
    existing.write_text("{}")
    with pytest.raises(SystemExit):
        script.main(["--dataset", "research-holdout", "--output", str(existing)])
    assert "Pass --overwrite" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        script.main(["--output", str(EXPERIMENT), "--overwrite"])
    assert "immutable" in capsys.readouterr().err


def test_original_lexical_baseline_is_preserved():
    # The first baseline is a historical record for later retrieval comparisons.
    # Write a new experiment file instead of editing this one.
    assert _sha256(EXPERIMENT) == EXPERIMENT_SHA256
    report = RetrievalReport.model_validate_json(EXPERIMENT.read_bytes())
    full = report.metrics["full_filings"]
    assert (full.filing_queries, full.matched_passages, full.expected_passages) == (
        51,
        55,
        59,
    )
    assert report.stages["all"]["selected_for_summary"] == 76
