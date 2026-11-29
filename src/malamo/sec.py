import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol, Self
from urllib.parse import quote

import httpx
from pydantic import AwareDatetime, BaseModel, Field, StrictInt, model_validator

from malamo.evidence import Filing, Issuer, SourceRecord

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
DATA_ROOT = "https://data.sec.gov"
ARCHIVES_ROOT = "https://www.sec.gov/Archives/edgar/data"
ANNUAL_FORMS = {"10-K", "10-K/A"}
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
US_JURISDICTIONS = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO "
    "MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY "
    "AS GU MP PR VI".split()
)


class SecError(Exception):
    """An unavailable or unsuitable SEC source."""


@dataclass(frozen=True)
class Document:
    source: SourceRecord
    data: dict[str, Any]


class SecSource(Protocol):
    def get(self, url: str) -> Document: ...


def submissions_url(cik: int) -> str:
    return f"{DATA_ROOT}/submissions/CIK{cik:010d}.json"


def company_facts_url(cik: int) -> str:
    return f"{DATA_ROOT}/api/xbrl/companyfacts/CIK{cik:010d}.json"


def _document(url: str, retrieved_at: datetime, content: bytes) -> Document:
    try:
        data = json.loads(content, parse_float=Decimal)
    except ValueError as exc:
        raise SecError(f"Invalid JSON from {url}.") from exc
    if not isinstance(data, dict):
        raise SecError(f"Expected a JSON object from {url}.")
    source = SourceRecord(
        url=url, retrieved_at=retrieved_at, sha256=hashlib.sha256(content).hexdigest()
    )
    return Document(source, data)


class LiveSecSource:
    """Fetch SEC documents with a process-local request interval and bounded retries."""

    def __init__(
        self, client: httpx.Client, *, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self.client = client
        self.sleep = sleep
        self.last_request = float("-inf")

    def get(self, url: str) -> Document:
        for attempt in range(3):
            pause = 0.25 - (time.monotonic() - self.last_request)
            if pause > 0:
                self.sleep(pause)
            self.last_request = time.monotonic()
            try:
                response = self.client.get(url)
            except httpx.TransportError as exc:
                if attempt == 2:
                    reason = (
                        "timed out"
                        if isinstance(exc, httpx.TimeoutException)
                        else "failed"
                    )
                    raise SecError(
                        f"Request {reason} after 3 attempts for {url}."
                    ) from exc
                self.sleep(0.5 * 2**attempt)
                continue

            if response.is_success:
                return _document(url, datetime.now(UTC), response.content)
            delay = max(_retry_after(response), 0.5 * 2**attempt)
            if response.status_code in RETRYABLE_STATUS and attempt < 2 and delay <= 5:
                self.sleep(delay)
                continue
            suffix = (
                " Supply a known SEC CIK with --cik to skip ticker lookup."
                if (url == TICKERS_URL)
                else ""
            )
            raise SecError(
                f"SEC returned HTTP {response.status_code} for {url}.{suffix}"
            )

        raise AssertionError("All request attempts should return or raise.")


def _retry_after(response: httpx.Response) -> float:
    value = response.headers.get("Retry-After", "")
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        deadline = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return max((deadline - datetime.now(UTC)).total_seconds(), 0)


class FixtureRecord(BaseModel):
    file: str
    retrieved_at: AwareDatetime
    sha256: str
    original_sha256: str | None = None


class FixtureManifest(BaseModel):
    as_of: date
    documents: dict[str, FixtureRecord]


class FixtureSecSource:
    def __init__(self, directory: Path) -> None:
        self.directory = directory.resolve()
        try:
            self.manifest = FixtureManifest.model_validate_json(
                (directory / "manifest.json").read_bytes()
            )
        except (OSError, ValueError) as exc:
            raise SecError(
                f"Cannot read the SEC fixture manifest in {directory}."
            ) from exc

    def get(self, url: str) -> Document:
        record = self.manifest.documents.get(url)
        if record is None:
            raise SecError(f"The offline snapshot has no document for {url}.")
        path = (self.directory / record.file).resolve()
        if not path.is_relative_to(self.directory):
            raise SecError(f"Fixture path outside the snapshot for {url}.")
        try:
            document = _document(url, record.retrieved_at, path.read_bytes())
        except OSError as exc:
            raise SecError(
                f"Cannot read the offline snapshot document for {url}."
            ) from exc
        if document.source.sha256 != record.sha256:
            raise SecError(f"Offline snapshot checksum mismatch for {url}.")
        return document


class _TickerEntry(BaseModel):
    ticker: str
    cik_str: int = Field(gt=0, le=9_999_999_999)


def find_cik(document: Document, ticker: str) -> int:
    matches = {
        _TickerEntry.model_validate(entry).cik_str
        for entry in document.data.values()
        if isinstance(entry, dict) and entry.get("ticker") == ticker
    }
    if not matches:
        raise SecError(
            f"Ticker {ticker} was not found in the SEC ticker index for this run."
        )
    if len(matches) > 1:
        raise SecError(
            f"Ticker {ticker} maps to multiple issuers. Supply --cik to choose one."
        )
    return matches.pop()


class _RecentFilings(BaseModel):
    form: list[str]
    filing_date: list[str] = Field(alias="filingDate")
    report_date: list[str] = Field(alias="reportDate")
    accession_number: list[str] = Field(alias="accessionNumber")
    primary_document: list[str] = Field(alias="primaryDocument")

    @model_validator(mode="after")
    def columns_have_equal_lengths(self) -> Self:
        columns = (
            self.form,
            self.filing_date,
            self.report_date,
            self.accession_number,
            self.primary_document,
        )
        if len({len(column) for column in columns}) != 1:
            raise ValueError("SEC filing columns have unequal lengths.")
        return self


class _FilingHistory(BaseModel):
    recent: _RecentFilings


class _Submissions(BaseModel):
    cik: int
    name: str = Field(min_length=1)
    sic: int = Field(ge=0, le=9999)
    state_of_incorporation: str = Field(alias="stateOfIncorporation")
    tickers: list[str]
    exchanges: list[str]
    filings: _FilingHistory


def read_submissions(
    document: Document, ticker: str, cik: int, as_of: date
) -> tuple[Issuer, dict[str, Filing]]:
    data = _Submissions.model_validate(document.data)
    if data.cik != cik or ticker not in data.tickers:
        raise SecError(
            f"SEC submissions do not match ticker {ticker} and CIK {cik:010d}."
        )
    if data.state_of_incorporation not in US_JURISDICTIONS:
        raise SecError(
            "The initial scope covers issuers incorporated in the United States."
        )
    if 6000 <= data.sic < 6800:
        raise SecError(
            f"SEC SIC {data.sic} is outside the initial non-financial issuer scope."
        )
    if not any(
        exchange and exchange.upper() not in {"NONE", "OTC"}
        for exchange in data.exchanges
    ):
        raise SecError("The issuer has no exchange listing in SEC Submissions.")

    issuer = Issuer(ticker=ticker, cik=cik, name=data.name)
    recent = data.filings.recent
    filings: dict[str, Filing] = {}
    for form, filed, period_end, accession, primary in zip(
        recent.form,
        recent.filing_date,
        recent.report_date,
        recent.accession_number,
        recent.primary_document,
        strict=True,
    ):
        if form not in ANNUAL_FORMS or not period_end:
            continue
        filename = (
            quote(primary, safe="")
            if primary not in {"", ".", ".."}
            else f"{accession}-index.html"
        )
        filing = Filing(
            accession=accession,
            form=form,
            filed_on=filed,
            period_end=period_end,
            url=f"{ARCHIVES_ROOT}/{cik}/{accession.replace('-', '')}/{filename}",
        )
        if filing.period_end <= filing.filed_on <= as_of:
            filings[accession] = filing
    return issuer, filings


class _CompanyFacts(BaseModel):
    cik: int
    facts: dict[str, dict[str, Any]]


class _Fact(BaseModel):
    start: date
    end: date
    val: StrictInt | Decimal
    accn: str
    filed: date
    form: str


class _Concept(BaseModel):
    units: dict[str, list[dict[str, Any]]]


def annual_observations(
    document: Document,
    cik: int,
    filings: dict[str, Filing],
    concept_names: set[str],
    period_ends: set[date],
) -> list[tuple[str, _Fact, Filing]]:
    data = _CompanyFacts.model_validate(document.data)
    if data.cik != cik:
        raise SecError(f"Company Facts does not match CIK {cik:010d}.")

    us_gaap = data.facts.get("us-gaap", {})
    end_dates = {end.isoformat() for end in period_ends}
    observations = []
    for name in sorted(concept_names & us_gaap.keys()):
        concept = _Concept.model_validate(us_gaap[name])
        for raw in concept.units.get("USD", []):
            filing = filings.get(raw.get("accn"))
            if (
                filing is None
                or raw.get("end") not in end_dates
                or not raw.get("start")
            ):
                continue
            fact = _Fact.model_validate(raw)
            if (
                350 <= (fact.end - fact.start).days + 1 <= 380
                and fact.end <= filing.period_end
                and fact.form == filing.form
                and fact.filed == filing.filed_on
            ):
                observations.append((name, fact, filing))
    return observations
