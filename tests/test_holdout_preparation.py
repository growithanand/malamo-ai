import hashlib
import importlib.util
import json
import socket
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest

from malamo.evaluation import ExpectedPassage, passage_matches
from malamo.filings import extract_passages
from malamo.retrieval_eval import (
    DEVELOPMENT_SUITE,
    RetrievalDataset,
    evidence_groups,
)
from malamo.sec import FixtureSecSource, SecError

ROOT = Path(__file__).resolve().parents[1]
PROPOSED = ROOT / "evals/proposed/independent-retrieval/questions.json"
FULL_FILINGS = ROOT / "evals/fixtures/full-filings"


def load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_holdout_is_isolated_and_frozen():
    data = json.loads(PROPOSED.read_text(encoding="utf-8"))
    dataset = RetrievalDataset.model_validate(data)
    # The legacy passages field stays empty; evidence lives in groups.
    assert all(not case.passages for case in dataset.cases)
    negatives = [case for case in data["cases"] if "negative_justification" in case]
    assert all(case["expect_no_passages"] for case in negatives)
    statuses = {case["annotation_status"] for case in data["cases"]}
    assert statuses == {"reviewed", "excluded"}
    assert data["status"].startswith("frozen")
    # The cases parse as evidence groups, with the legacy passages field empty.
    excluded = {c["id"] for c in data["cases"] if c["annotation_status"] == "excluded"}
    active_cases = [
        c for c in dataset.cases if not c.expect_no_passages and c.id not in excluded
    ]
    assert all(evidence_groups(case) for case in active_cases)
    assert all(not case.extraction_gaps for case in dataset.cases)
    active = [c for c in data["cases"] if c["annotation_status"] != "excluded"]
    assert 20 <= len(active) <= 30
    assert {c["company"] for c in active} == {"JNJ", "NKE", "DAL", "LMT"}
    for spec in DEVELOPMENT_SUITE:
        assert "proposed" not in spec.cases
        assert "independent-retrieval" not in spec.fixtures
        cases = json.loads((ROOT / spec.cases).read_text(encoding="utf-8"))["cases"]
        assert not {case["company"].upper() for case in cases} & {
            "JNJ",
            "NKE",
            "DAL",
            "LMT",
        }


def test_holdout_annotations_are_verbatim_in_the_frozen_filings():
    data = json.loads(PROPOSED.read_text(encoding="utf-8"))
    source = FixtureSecSource(ROOT / data["fixtures"])
    by_file = {r.file: url for url, r in source.manifest.documents.items()}
    passages, texts = {}, {}
    for case in data["cases"]:
        if case["annotation_status"] == "excluded":
            assert case["exclusion_reason"]
            continue
        scope = {item["accession"]: item for item in case["fiscal_scope"]}
        for item in scope.values():
            url = by_file[item["file"]]
            assert url == item["url"]
            assert source.manifest.documents[url].sha256 == item["sha256"]
            if url not in passages:
                document = source.get_raw(url)
                passages[url] = extract_passages(document)
                texts[url] = document.content.decode("utf-8", "replace")
        if "negative_justification" in case:
            assert len(case["negative_justification"]) > 40
            assert not case.get("evidence")
            continue
        assert case["evidence"]
        for facet in case["evidence"]:
            assert facet["options"]
            for option in facet["options"]:
                url = scope[option["accession"]]["url"]
                expected = ExpectedPassage(
                    accession=option["accession"],
                    section=option["section"],
                    anchor=option["anchor"],
                    contains=option["contains"],
                )
                matches = [
                    p.id
                    for p in passages[url]
                    if passage_matches(option["accession"], url, p, expected)
                ]
                assert option["passage_id"] in matches, (case["id"], option)
                assert sorted(matches) == sorted(
                    [option["passage_id"], *option["also_matches"]]
                )
        # Historical gaps record what the parser dropped at annotation time.
        # They stay as disclosure; the running-header fix extracted each one.
        for gap in case.get("historical_extraction_gaps", {}).get("gaps", []):
            url = scope[gap["accession"]]["url"]
            assert all(word in texts[url] for word in gap["raw_quote"].split()[:4])
            assert gap["status"] == "resolved"
            extracted = [
                p.id
                for p in passages[url]
                if gap["raw_quote"].casefold() in p.text.casefold()
            ]
            assert extracted == gap["now_extracted_as"]
        # A recorded ceiling means the required groups cannot fit in the budget.
        for ceiling in case.get("coverage_ceiling", []):
            assert ceiling["min_passages"] > ceiling["k"]
            assert ceiling["max_recall_at_k"] < 1


def test_capture_writes_a_verifiable_snapshot_without_the_network(
    tmp_path, monkeypatch
):
    def no_network(*args, **kwargs):
        pytest.fail("The capture test tried to connect to the network.")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    script = load_script("capture_sec_fixtures")

    @contextmanager
    def frozen_source(mode, fixture_dir):
        assert mode == "live"
        yield FixtureSecSource(FULL_FILINGS)

    monkeypatch.setattr(script, "open_source", frozen_source)
    output = tmp_path / "snapshot"
    manifest = script.capture(["HD"], date(2025, 11, 1), 2, output)
    files = sorted(record["file"] for record in manifest["documents"].values())
    assert files == [
        "company_tickers.json",
        "hd-2024-01-28.htm",
        "hd-2025-02-02.htm",
        "hd_facts.json",
        "hd_submissions.json",
    ]
    snapshot = FixtureSecSource(output)
    original = FixtureSecSource(FULL_FILINGS)
    for url in manifest["documents"]:
        assert snapshot.get_raw(url).content == original.get_raw(url).content
    with pytest.raises(SecError, match="never modified"):
        script.capture(["HD"], date(2025, 11, 1), 2, output)


def test_passage_dump_lists_every_passage_in_document_order(tmp_path):
    script = load_script("dump_filing_passages")
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    manifest = json.loads((FULL_FILINGS / "manifest.json").read_text())
    keep = {
        url: record
        for url, record in manifest["documents"].items()
        if record["file"] == "unp-2024-12-31.htm"
    }
    for record in keep.values():
        name = f"{record['file']}.gz"
        (snapshot / name).write_bytes((FULL_FILINGS / name).read_bytes())
    (snapshot / "manifest.json").write_text(
        json.dumps({"as_of": manifest["as_of"], "documents": keep})
    )
    [written] = script.dump(snapshot, tmp_path / "out")
    text = written.read_text(encoding="utf-8")
    headings = [line for line in text.splitlines() if line.startswith("## P")]
    numbers = [int(line.split()[1][1:]) for line in headings]
    assert numbers == list(range(1, len(numbers) + 1)) and len(numbers) > 100
    assert "· risk_factors · #" in text


def test_capture_refuses_an_issuer_without_enough_filings(tmp_path, monkeypatch):
    script = load_script("capture_sec_fixtures")

    @contextmanager
    def frozen_source(mode, fixture_dir):
        yield FixtureSecSource(FULL_FILINGS)

    monkeypatch.setattr(script, "open_source", frozen_source)
    with pytest.raises(SecError, match=r"original 10-K\(s\) filed by 2025-11-01"):
        script.capture(["HD"], date(2025, 11, 1), 50, tmp_path / "snapshot")
    assert not (tmp_path / "snapshot").exists()


def test_frozen_dataset_and_fixtures_match_the_recorded_checksums():
    freeze = json.loads((PROPOSED.parent / "freeze.json").read_text(encoding="utf-8"))

    def sha256(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    assert sha256(ROOT / freeze["dataset"]["path"]) == freeze["dataset"]["sha256"]
    fixtures = ROOT / freeze["fixtures"]["path"]
    assert sha256(fixtures / "manifest.json") == freeze["fixtures"]["manifest_sha256"]
    files = {path.name: sha256(path) for path in sorted(fixtures.glob("*.gz"))}
    assert files == freeze["fixtures"]["files"]
    counts = freeze["counts"]
    assert (counts["active_cases"], counts["required_groups"]) == (23, 52)
    assert counts["historical_extraction_gaps"] == 4
    assert freeze["excluded_companies"] == ["XOM"]
