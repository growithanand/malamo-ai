import argparse
import hashlib
import json
import os
from datetime import date
from pathlib import Path
from time import perf_counter

from pydantic import BaseModel, Field

from malamo.evidence import FilingAnswer, MetricChange, MetricExplanation
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import investigate
from malamo.questions import answer_question
from malamo.sec import FixtureSecSource, SecError
from malamo.synthesis import add_gemini_synthesis

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "cases" / "filing-synthesis.json"


class SynthesisCase(BaseModel):
    id: str
    company: str
    question: str
    expected: str
    as_of: date | None = None
    retrieval_question: str | None = None
    investigation_question: str | None = None


class SynthesisDataset(BaseModel):
    as_of: date
    cases: list[SynthesisCase] = Field(min_length=1)


def _collect_evidence(
    case: SynthesisCase, source: FixtureSecSource, cutoff: date
) -> tuple[FilingAnswer, list[MetricChange], list[MetricExplanation]]:
    if case.investigation_question:
        report = investigate(
            case.company, case.investigation_question, source, cutoff, "offline"
        )
        answer = next(
            (
                step.result
                for step in report.results
                if isinstance(step.result, FilingAnswer)
            ),
            None,
        )
        if answer is None:
            raise ValueError(
                f"The investigation for {case.id} did not return a filing answer."
            )
        return (
            answer.model_copy(update={"question": case.question}),
            report.metric_changes,
            report.metric_explanations,
        )
    answer = answer_question(
        case.company,
        case.retrieval_question or case.question,
        source,
        cutoff,
        "offline",
    )
    answer.question = case.question
    return answer, [], []


def run(
    fixture_dir: Path, *, api_key: str = "", model: str | None = None
) -> dict[str, object]:
    dataset_bytes = CASES.read_bytes()
    dataset = SynthesisDataset.model_validate_json(dataset_bytes)
    source = FixtureSecSource(fixture_dir)
    if dataset.as_of > source.manifest.as_of:
        raise ValueError("The evaluation cutoff exceeds the SEC snapshot cutoff.")
    if model and not api_key:
        raise ValueError("Set GEMINI_API_KEY before running the synthesis comparison.")

    prepared = []
    for case in dataset.cases:
        cutoff = case.as_of or dataset.as_of
        answer, calculations, quotes = _collect_evidence(case, source, cutoff)
        if answer.status == "failed":
            raise ValueError(
                f"Unable to prepare evidence for {case.id}. {' '.join(answer.notes)}"
            )
        prepared.append((case, answer, calculations, quotes))

    results = []
    for case, answer, calculations, quotes in prepared:
        evidence = [passage.model_dump(mode="json") for passage in answer.passages]
        result = {
            "case": case.model_dump(mode="json"),
            "as_of": answer.as_of.isoformat(),
            "filing": answer.filing.model_dump(mode="json") if answer.filing else None,
            "evidence": evidence,
            "evidence_sha256": hashlib.sha256(
                json.dumps(evidence, sort_keys=True).encode()
            ).hexdigest(),
            "baseline": {
                "status": answer.status,
                "notes": list(answer.notes),
                "calculations": [item.model_dump(mode="json") for item in calculations],
                "quotes": [item.model_dump(mode="json") for item in quotes],
            },
        }
        if model:
            baseline_notes = len(answer.notes)
            started = perf_counter()
            outcome = add_gemini_synthesis(answer, api_key, model)
            result["gemini"] = {
                "outcome": outcome,
                "elapsed_ms": round((perf_counter() - started) * 1000, 3),
                "claims": [claim.model_dump(mode="json") for claim in answer.claims],
                "usage": answer.usage.model_dump(mode="json") if answer.usage else None,
                "notes": answer.notes[baseline_notes:],
            }
        results.append(result)
    return {
        "dataset_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
        "fixture_manifest_sha256": hashlib.sha256(
            (source.directory / "manifest.json").read_bytes()
        ).hexdigest(),
        "cases": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare final answers on the same SEC excerpts."
    )
    parser.add_argument(
        "--fixture-dir", type=Path, default=ROOT / "evals" / "fixtures" / "full-filings"
    )
    parser.add_argument(
        "--gemini",
        action="store_true",
        help="Request one answer per case with evidence.",
    )
    args = parser.parse_args()
    model = (
        (os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL)
        if args.gemini
        else None
    )
    try:
        report = run(
            args.fixture_dir,
            model=model,
            api_key=os.environ.get("GEMINI_API_KEY", "").strip() if model else "",
        )
    except (OSError, ValueError, SecError) as exc:
        parser.exit(1, f"Could not run synthesis evaluation. {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
