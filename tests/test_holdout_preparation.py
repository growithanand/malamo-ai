import importlib.util
import json
import socket
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest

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


def test_proposed_holdout_is_unannotated_and_outside_the_development_suite():
    data = json.loads(PROPOSED.read_text(encoding="utf-8"))
    dataset = RetrievalDataset.model_validate(data)
    assert all(not case.passages for case in dataset.cases)
    assert {case["annotation_status"] for case in data["cases"]} == {
        "requires_annotation",
        "requires_absence_check",
    }
    assert 20 <= len(dataset.cases) <= 30
    assert len({case.company for case in dataset.cases}) == 5
    assert all("proposed" not in spec.cases for spec in DEVELOPMENT_SUITE)
    used = set()
    for spec in DEVELOPMENT_SUITE:
        cases = json.loads((ROOT / spec.cases).read_text(encoding="utf-8"))["cases"]
        used |= {case["company"].upper() for case in cases}
    assert not used & {case.company for case in dataset.cases}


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
