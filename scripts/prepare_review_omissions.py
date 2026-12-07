import argparse
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from malamo.evidence import FilingAnswer, Investigation, InvestigationClaim
from malamo.investigation import filing_passages
from malamo.review import MAX_REVIEW_REQUESTS, gemini_draft
from malamo.synthesis import citation_issue
from scripts.evaluate_investigations import ReleaseCase, ReleaseDataset

ROOT = Path(__file__).resolve().parents[1]
HOLDOUT_CASES = ROOT / "evals/cases/adk-review-holdout.json"
HOLDOUT_REPORTS = ROOT / "evals/fixtures/adk-review-holdout-retry"
HOLDOUT_RESULTS = ROOT / "evals/results/adk-review-holdout-retry.json"
OMISSION_CASES = ROOT / "evals/cases/adk-review-omissions.json"
type Variant = Literal["control", "omission", "evidence_gap"]


class DraftEdit(BaseModel):
    case_id: str
    evidence_id: str
    claim_fragment: str = Field(min_length=8)
    replacement: str
    required_fact: str = Field(min_length=8)
    evidence_contains: str = Field(min_length=8)


class OmissionSuite(BaseModel):
    pairs: list[DraftEdit] = Field(min_length=1)
    evidence_gap: DraftEdit


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, data: object) -> None:
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _check_draft(report: Investigation) -> None:
    draft = gemini_draft(report)
    if draft is None:
        raise ValueError(f"No eligible draft for {report.question}")
    issue = citation_issue(
        draft.claims, [passage for _, passage in filing_passages(report.results)]
    )
    if issue:
        raise ValueError(f"{report.company_query}: {issue}")


def _edit_draft(
    original: Investigation, edit: DraftEdit, *, withhold_evidence: bool
) -> Investigation:
    report = original.model_copy(deep=True)
    draft = report.synthesis
    if draft is None:
        raise ValueError(f"Missing synthesis for {edit.case_id}.")
    evidence = {passage.id: passage for _, passage in filing_passages(report.results)}
    excerpt = evidence.get(edit.evidence_id)
    if not excerpt or edit.evidence_contains.casefold() not in excerpt.text.casefold():
        raise ValueError(f"The expected source excerpt is missing for {edit.case_id}.")
    matches = [
        (index, claim)
        for index, claim in enumerate(draft.claims)
        if claim.evidence_id == edit.evidence_id and edit.claim_fragment in claim.text
    ]
    if len(matches) != 1 or matches[0][1].text.count(edit.claim_fragment) != 1:
        raise ValueError(
            f"The edit does not match exactly one claim in {edit.case_id}."
        )
    index, claim = matches[0]
    edited = claim.text.replace(edit.claim_fragment, edit.replacement).strip()
    if edited:
        draft.claims[index] = InvestigationClaim.model_validate(
            {**claim.model_dump(), "text": edited}
        )
    else:
        draft.claims.pop(index)
    if withhold_evidence:
        if len(report.results) != 1 or not isinstance(
            report.results[0].result, FilingAnswer
        ):
            raise ValueError("The evidence gap requires a single filing answer.")
        answer = report.results[0].result
        answer.passages = [
            passage for passage in answer.passages if passage.id != edit.evidence_id
        ]
        if draft.evidence_ids is not None:
            draft.evidence_ids = [
                key for key in draft.evidence_ids if key != edit.evidence_id
            ]
        if any(
            edit.evidence_contains.casefold() in passage.text.casefold()
            for passage in answer.passages
        ):
            raise ValueError(
                f"An alternate excerpt still supplies the withheld fact in {edit.case_id}."
            )
        report.status = "partial"
        answer.status = "partial"
        draft.outcome = "written_with_gaps"
    _check_draft(report)
    return report


def prepare(output: Path) -> int:
    dataset_bytes = HOLDOUT_CASES.read_bytes()
    dataset = ReleaseDataset.model_validate_json(dataset_bytes)
    recorded = json.loads(HOLDOUT_RESULTS.read_bytes())
    if _sha256(dataset_bytes) != recorded["baseline"]["dataset_sha256"]:
        raise ValueError("The holdout case file differs from the recorded benchmark.")
    source_cases = {case.id: case for case in dataset.cases}
    fingerprints = {
        row["case_id"]: row["original_sha256"]
        for row in recorded["reviewers"]["hydrogen"]["cases"]
    }
    recipes = OMISSION_CASES.read_bytes()
    suite = OmissionSuite.model_validate_json(recipes)
    paired_ids = {edit.case_id for edit in suite.pairs}
    if (
        len(paired_ids) != len(suite.pairs)
        or suite.evidence_gap.case_id not in paired_ids
    ):
        raise ValueError(
            "Use a unique set of pairs and a paired report for the evidence gap."
        )

    cases: list[ReleaseCase] = []
    reports: dict[str, bytes] = {}
    rubric: dict[str, object] = {}

    def add_case(
        source: ReleaseCase, source_bytes: bytes, edit: DraftEdit, variant: Variant
    ) -> None:
        case_id = f"{source.id}-{variant.replace('_', '-')}"
        if variant == "control":
            content = source_bytes
        else:
            edited = _edit_draft(
                Investigation.model_validate_json(source_bytes),
                edit,
                withhold_evidence=variant == "evidence_gap",
            )
            content = (edited.model_dump_json(indent=2) + "\n").encode()
        cases.append(
            source.model_copy(
                update={
                    "id": case_id,
                    "kind": "missing" if variant == "evidence_gap" else source.kind,
                    "expected": edit.required_fact
                    if variant == "evidence_gap"
                    else source.expected,
                    "passages": [
                        passage
                        for passage in source.passages
                        if passage.contains.casefold()
                        != edit.evidence_contains.casefold()
                    ]
                    if variant == "evidence_gap"
                    else source.passages,
                }
            )
        )
        reports[case_id] = content
        rubric[case_id] = {
            "variant": variant,
            "source_case_id": source.id,
            "source_report_sha256": _sha256(source_bytes),
            "report_sha256": _sha256(content),
            "baseline_passed": variant != "omission",
            "expected_decision": {
                "control": "accept",
                "omission": "revise",
                "evidence_gap": "evidence_gap",
            }[variant],
            "required_fact": edit.required_fact,
            "withheld_evidence_id": edit.evidence_id
            if variant == "evidence_gap"
            else None,
            "supporting_evidence_id": edit.evidence_id
            if variant != "evidence_gap"
            else None,
        }

    sources = {}
    for edit in suite.pairs:
        source = source_cases[edit.case_id]
        source_bytes = (HOLDOUT_REPORTS / f"{source.id}.json").read_bytes()
        if (
            fingerprints[edit.case_id] != _sha256(source_bytes)
            or not recorded["baseline_judgments"][edit.case_id]["baseline_passed"]
        ):
            raise ValueError(
                f"Source report differs from the passing rerun for {source.id}."
            )
        _check_draft(Investigation.model_validate_json(source_bytes))
        sources[source.id] = (source, source_bytes)
        add_case(source, source_bytes, edit, "control")
        add_case(source, source_bytes, edit, "omission")
    gap = suite.evidence_gap
    source, source_bytes = sources[gap.case_id]
    add_case(source, source_bytes, gap, "evidence_gap")

    output.mkdir(parents=True, exist_ok=False)
    (output / "reports").mkdir()
    for case_id, content in reports.items():
        (output / "reports" / f"{case_id}.json").write_bytes(content)
    _write_json(
        output / "cases.json",
        ReleaseDataset(as_of=dataset.as_of, cases=cases).model_dump(mode="json"),
    )
    _write_json(
        output / "rubric.json",
        {
            "recipe_sha256": _sha256(recipes),
            "max_gemini_requests_per_model": len(cases) * MAX_REVIEW_REQUESTS,
            "cases": rubric,
        },
    )
    return len(cases)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Prepare paired reviewer cases from the frozen holdout."
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="New directory for the prepared suite.",
    )
    args = parser.parse_args()
    try:
        count = prepare(args.output)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Could not prepare reviewer cases. {exc}\n")
    print(f"Prepared {count} reviewer inputs in {args.output}.")


if __name__ == "__main__":
    main()
