import importlib.util
import json
import socket
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest

from malamo.evaluation import ExpectedPassage, passage_matches
from malamo.filings import extract_passages
from malamo.retrieval_eval import DEVELOPMENT_SUITE, RetrievalDataset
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


def test_holdout_is_isolated_and_unreviewed():
    data = json.loads(PROPOSED.read_text(encoding="utf-8"))
    dataset = RetrievalDataset.model_validate(data)
    # Scoring fields stay empty until review, so no harness can score the cases.
    assert all(not case.passages for case in dataset.cases)
    negatives = [case for case in data["cases"] if "negative_justification" in case]
    assert all(case["expect_no_passages"] for case in negatives)
    statuses = {case["annotation_status"] for case in data["cases"]}
    assert statuses == {
        "annotated_requires_review",
        "extraction_gap_requires_review",
        "excluded",
    }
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
        assert case["evidence"] or case["extraction_gaps"]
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
        # Gaps record what the parser dropped when the case was annotated. The
        # running-header fix now extracts all four Delta gaps; the annotations
        # are revised during review, so only the source text is checked here.
        for gap in case.get("extraction_gaps", []):
            url = scope[gap["accession"]]["url"]
            words = gap["raw_quote"].split()[:4]
            assert all(word in texts[url] for word in words)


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
