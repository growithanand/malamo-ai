"""Investigation reports render when financial evidence spans several results."""

from pathlib import Path

from malamo.evidence import FinancialReport, Investigation
from malamo.report import render_investigation

UPS = Path(__file__).resolve().parents[1] / "examples" / "ups-operating-cash-flow.json"


def test_metric_changes_cite_records_from_any_financial_result():
    report = Investigation.model_validate_json(UPS.read_text(encoding="utf-8"))
    [step] = [s for s in report.results if isinstance(s.result, FinancialReport)]
    change = report.metric_changes[0]
    # The agent retrieved annual financials twice: the earlier year's record
    # is only in the second result, which the first rendering pass lacked.
    earlier_id = change.earlier_evidence_ids[0]
    first = step.result.model_copy(
        update={
            "evidence": {
                key: value
                for key, value in step.result.evidence.items()
                if key != earlier_id
            }
        }
    )
    second = step.result.model_copy(
        update={"evidence": {earlier_id: step.result.evidence[earlier_id]}}
    )
    report.results = [
        step.model_copy(update={"result": first}),
        step.model_copy(update={"result": second}),
    ]

    markdown = render_investigation(report)

    record = step.result.evidence[earlier_id]
    assert (record.statement_url or record.filing.url) in markdown
    # The changes are shown once, not once per financial result.
    assert markdown.count(f"{change.earlier_end} [10-K]") == 1
