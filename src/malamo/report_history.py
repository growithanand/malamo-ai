import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from malamo.evidence import (
    FilingAnswer,
    FilingComparison,
    FinancialReport,
    Investigation,
    Report,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS saved_reports (
    report_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    company TEXT NOT NULL,
    question TEXT,
    saved_at TEXT NOT NULL,
    payload TEXT NOT NULL
)
"""
_REPORT_MODELS = {
    "research": FinancialReport,
    "ask": FilingAnswer,
    "compare": FilingComparison,
    "investigate": Investigation,
}
_REPORT_KINDS = {model: kind for kind, model in _REPORT_MODELS.items()}


class ReportHistoryError(Exception):
    """A problem accessing the local report history."""


class SavedReport(BaseModel):
    report_id: str
    kind: Literal["research", "ask", "compare", "investigate"]
    company: str
    question: str | None
    saved_at: datetime


@contextmanager
def _open_history(
    path: Path, *, writable: bool = False
) -> Iterator[sqlite3.Connection]:
    try:
        if writable:
            path.parent.mkdir(parents=True, exist_ok=True)
        mode = "rwc" if writable else "ro"
        address = f"{path.resolve().as_uri()}?mode={mode}"
        with closing(sqlite3.connect(address, uri=True)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            if writable:
                connection.execute(_SCHEMA)
            yield connection
    except (OSError, sqlite3.Error) as exc:
        raise ReportHistoryError("Cannot access the local report history.") from exc


def save_report(path: Path, report: Report) -> str:
    kind = _REPORT_KINDS[type(report)]
    payload = report.model_dump_json()
    report_id = hashlib.sha256(f"{kind}\n{payload}".encode()).hexdigest()
    if isinstance(report, FinancialReport):
        company, question = report.ticker, None
    else:
        company, question = report.company_query, report.question
    if report.issuer:
        company = report.issuer.ticker

    with _open_history(path, writable=True) as connection:
        connection.execute(
            """
            INSERT INTO saved_reports
                (report_id, kind, company, question, saved_at, payload)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(report_id) DO NOTHING
            """,
            (
                report_id,
                kind,
                company,
                question,
                datetime.now(UTC).isoformat(),
                payload,
            ),
        )
    return report_id


def list_reports(path: Path) -> list[SavedReport]:
    try:
        path.stat()
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise ReportHistoryError("Cannot access the local report history.") from exc

    with _open_history(path) as connection:
        # The database also holds conversations, so it can exist before any
        # report is saved.
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'saved_reports'"
        ).fetchone():
            return []
        rows = connection.execute(
            """
            SELECT report_id, kind, company, question, saved_at
            FROM saved_reports
            ORDER BY saved_at DESC, report_id
            """
        ).fetchall()
    try:
        return [SavedReport.model_validate(dict(row)) for row in rows]
    except ValidationError as exc:
        raise ReportHistoryError(
            "The report history contains invalid entries."
        ) from exc


def delete_report(path: Path, report_id: str) -> None:
    """Remove a saved report; missing reports are ignored."""
    try:
        path.stat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ReportHistoryError("Cannot access the local report history.") from exc
    with _open_history(path, writable=True) as connection:
        connection.execute(
            "DELETE FROM saved_reports WHERE report_id = ?", (report_id,)
        )


def load_report(path: Path, report_id: str) -> Report:
    with _open_history(path) as connection:
        row = connection.execute(
            "SELECT kind, payload FROM saved_reports WHERE report_id = ?", (report_id,)
        ).fetchone()
    if row is None:
        raise ReportHistoryError("The selected report is unavailable.")

    try:
        return _REPORT_MODELS[row["kind"]].model_validate_json(row["payload"])
    except (KeyError, ValidationError) as exc:
        raise ReportHistoryError("The saved report is invalid or unsupported.") from exc
