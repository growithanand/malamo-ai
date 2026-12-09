import gzip
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol, Self
from urllib.parse import quote
from zlib import error as ZlibError

import httpx
from bs4 import BeautifulSoup, SoupStrainer, Tag
from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    StrictInt,
    ValidationError,
    model_validator,
)

from malamo.evidence import Filing, Issuer, Mode, SourceRecord

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
DATA_ROOT = "https://data.sec.gov"
ARCHIVES_ROOT = "https://www.sec.gov/Archives/edgar/data"
ANNUAL_FORMS = {"10-K", "10-K/A"}
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_FILING_BYTES = 24 * 1024 * 1024
US_JURISDICTIONS = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO "
    "MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY "
    "AS GU MP PR VI".split()
)
_US_JURISDICTION_NAMES = frozenset(
    (
        "alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|"
        "district of columbia|florida|georgia|hawaii|idaho|illinois|indiana|iowa|"
        "kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|"
        "mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|"
        "new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon|"
        "pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|"
        "utah|vermont|virginia|washington|west virginia|wisconsin|wyoming|"
        "american samoa|guam|northern mariana islands|puerto rico|u.s. virgin islands"
    ).split("|")
)


class SecError(Exception):
    """An unavailable or unsuitable SEC source."""


@dataclass(frozen=True)
class Document:
    source: SourceRecord
    data: dict[str, Any]


@dataclass(frozen=True)
class RawDocument:
    source: SourceRecord
    content: bytes


class SecSource(Protocol):
    def get(self, url: str) -> Document: ...

    def get_raw(self, url: str) -> RawDocument: ...


def submissions_url(cik: int) -> str:
    return f"{DATA_ROOT}/submissions/CIK{cik:010d}.json"


def company_facts_url(cik: int) -> str:
    return f"{DATA_ROOT}/api/xbrl/companyfacts/CIK{cik:010d}.json"


def _raw_document(url: str, retrieved_at: datetime, content: bytes) -> RawDocument:
    source = SourceRecord(
        url=url, retrieved_at=retrieved_at, sha256=hashlib.sha256(content).hexdigest()
    )
    return RawDocument(source, content)


def _json_document(raw: RawDocument) -> Document:
    url = raw.source.url
    try:
        data = json.loads(raw.content, parse_float=Decimal)
    except ValueError as exc:
        raise SecError(f"Invalid JSON from {url}.") from exc
    if not isinstance(data, dict):
        raise SecError(f"Expected a JSON object from {url}.")
    return Document(raw.source, data)


class LiveSecSource:
    """Fetch SEC documents with a process-local request interval and bounded retries."""

    def __init__(
        self, client: httpx.Client, *, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self.client = client
        self.sleep = sleep
        self.last_request = float("-inf")
        # Set by a caller with a deadline (the adaptive run's BoundedSource):
        # seconds left before no further request or retry may start.
        self.remaining: Callable[[], float] | None = None
        # Set by a caller that keeps a durable ledger: called immediately
        # before each physical attempt (retries included). It reserves the
        # attempt, re-checks the deadline, and returns a settle callback and
        # the seconds left; it raises SecError to suppress the attempt.
        self.dispatch: Callable[[str], tuple[Callable[[str], None], float]] | None = (
            None
        )
        self.request_count = 0

    def get(self, url: str) -> Document:
        return _json_document(self.get_raw(url))

    def _left(self, url: str) -> float:
        left = self.remaining() if self.remaining is not None else float("inf")
        if left <= 0:
            raise SecError(f"The run's time limit expired before requesting {url}.")
        return left

    def _wait(self, seconds: float, url: str) -> None:
        if seconds <= 0:
            return
        if seconds >= self._left(url):
            raise SecError(f"Waiting to retry {url} would pass the run's time limit.")
        self.sleep(seconds)

    def get_raw(self, url: str) -> RawDocument:
        configured = self.client.timeout.read
        for attempt in range(3):
            self._wait(0.25 - (time.monotonic() - self.last_request), url)
            left = self._left(url)
            settle: Callable[[str], None] | None = None
            if self.dispatch is not None:
                settle, left = self.dispatch(url)
            timeout = left if configured is None else min(configured, left)
            self.last_request = time.monotonic()
            self.request_count += 1
            try:
                if self.remaining is None and self.dispatch is None:
                    response = self.client.get(url)
                else:
                    response = self.client.get(url, timeout=timeout)
            except httpx.TransportError as exc:
                if settle is not None:
                    settle(f"transport error: {type(exc).__name__}")
                if attempt == 2:
                    reason = (
                        "timed out"
                        if isinstance(exc, httpx.TimeoutException)
                        else "failed"
                    )
                    raise SecError(
                        f"Request {reason} after 3 attempts for {url}."
                    ) from exc
                self._wait(0.5 * 2**attempt, url)
                continue

            if settle is not None:
                settle(f"HTTP {response.status_code}")
            if response.is_success:
                return _raw_document(url, datetime.now(UTC), response.content)
            delay = max(_retry_after(response), 0.5 * 2**attempt)
            if response.status_code in RETRYABLE_STATUS and attempt < 2 and delay <= 5:
                self._wait(delay, url)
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
        return _json_document(self.get_raw(url))

    def get_raw(self, url: str) -> RawDocument:
        record = self.manifest.documents.get(url)
        if record is None:
            raise SecError(f"The offline snapshot has no document for {url}.")
        path = self.directory / record.file
        compressed = not path.is_file()
        if compressed:
            path = path.with_name(f"{path.name}.gz")
        path = path.resolve()
        if not path.is_relative_to(self.directory):
            raise SecError(f"Fixture path outside the snapshot for {url}.")
        try:
            content = path.read_bytes()
            if compressed:
                content = gzip.decompress(content)
        except (OSError, EOFError, ZlibError) as exc:
            raise SecError(
                f"Cannot read the offline snapshot document for {url}."
            ) from exc
        document = _raw_document(url, record.retrieved_at, content)
        if document.source.sha256 != record.sha256:
            raise SecError(f"Offline snapshot checksum mismatch for {url}.")
        return document


@contextmanager
def open_source(mode: Mode, fixture_dir: Path | None) -> Iterator[SecSource]:
    if mode == "live":
        user_agent = os.environ.get("MALAMO_SEC_USER_AGENT", "").strip()
        if not user_agent or not user_agent.isascii() or not user_agent.isprintable():
            raise SecError(
                "Set MALAMO_SEC_USER_AGENT to an identifying name and contact."
            )
        with httpx.Client(
            headers={"User-Agent": user_agent}, timeout=httpx.Timeout(10)
        ) as client:
            yield LiveSecSource(client)
    else:
        if fixture_dir is None:
            raise SecError(
                "The checkpoint does not identify an offline fixture directory."
            )
        yield FixtureSecSource(fixture_dir)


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


def _company_name(value: str) -> str:
    words = re.findall(r"[^\W_]+", value.casefold())
    suffixes = {
        "inc",
        "incorporated",
        "co",
        "corp",
        "corporation",
        "company",
        "ltd",
        "limited",
        "plc",
        "llc",
    }
    while words and words[-1] in suffixes:
        words.pop()
    return " ".join(words)


def find_company(document: Document, query: str) -> tuple[str, int]:
    entries = [entry for entry in document.data.values() if isinstance(entry, dict)]
    ticker = query.upper().replace(".", "-")
    if any(entry.get("ticker") == ticker for entry in entries):
        return ticker, find_cik(document, ticker)

    name = _company_name(query)
    titles = [
        (entry, _company_name(entry["title"]))
        for entry in entries
        if isinstance(entry.get("title"), str)
    ]
    matches = [entry for entry, title in titles if name and title == name]
    if not matches and len(name) >= 3:
        matches = [entry for entry, title in titles if title.startswith(name + " ")]
    if not matches:
        raise SecError(
            f"Company {query!r} was not found in the SEC ticker index for this run."
        )
    validated = [_TickerEntry.model_validate(entry) for entry in matches]
    if len({entry.cik_str for entry in validated}) > 1:
        raise SecError(
            f"Company name {query!r} matches multiple issuers. Use the ticker."
        )
    entry = min(validated, key=lambda item: item.ticker)
    return entry.ticker, entry.cik_str


def search_company_index(document: Document, query: str) -> list[Issuer]:
    """Return unique indexed issuers in SEC order, prioritizing exact search matches."""
    ticker_query = query.strip().upper().replace(".", "-")
    name_query = _company_name(query)
    exact: list[Issuer] = []
    matches: list[Issuer] = []
    for entry in document.data.values():
        if not isinstance(entry, dict):
            continue
        ticker, title = entry.get("ticker"), entry.get("title")
        if not isinstance(title, str) or not re.fullmatch(
            r"[A-Z0-9][A-Z0-9.-]{0,19}", str(ticker)
        ):
            continue
        name = _company_name(title) if query else ""
        is_exact = bool(
            query and (ticker == ticker_query or (name_query and name == name_query))
        )
        if query and not (
            is_exact
            or str(ticker).startswith(ticker_query)
            or (name_query and name_query in name)
        ):
            continue
        try:
            row = _TickerEntry.model_validate(entry)
            issuer = Issuer(ticker=row.ticker, cik=row.cik_str, name=title)
        except ValidationError:
            continue
        (exact if is_exact else matches).append(issuer)
    by_cik = {}
    for issuer in [*exact, *matches]:
        by_cik.setdefault(issuer.cik, issuer)
    return list(by_cik.values())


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
    state_of_incorporation: str | None = Field(
        default=None, alias="stateOfIncorporation"
    )
    tickers: list[str]
    exchanges: list[str]
    filings: _FilingHistory


def filing_dei_facts(document: RawDocument, *names: str) -> list[Tag]:
    if len(document.content) > MAX_FILING_BYTES:
        return []
    accepted = {f"dei:{name.casefold()}" for name in names}

    def named_fact(name: str | None) -> bool:
        return name is not None and name.casefold() in accepted

    soup = BeautifulSoup(
        document.content,
        "html.parser",
        parse_only=SoupStrainer("ix:nonnumeric", attrs={"name": named_fact}),
    )
    return soup.find_all("ix:nonnumeric", attrs={"name": named_fact})


def _us_filing_jurisdiction(document: RawDocument, cik: int) -> bool:
    facts = filing_dei_facts(
        document, "EntityCentralIndexKey", "EntityIncorporationStateCountryCode"
    )
    contexts = {
        tag["contextref"]
        for tag in facts
        if tag["name"].casefold() == "dei:entitycentralindexkey"
        and tag.get("contextref")
        and tag.get_text(strip=True).lstrip("0") == str(cik)
    }
    jurisdictions = {
        " ".join(tag.get_text().casefold().split())
        for tag in facts
        if tag["name"].casefold() == "dei:entityincorporationstatecountrycode"
        and tag.get("contextref") in contexts
    }
    if len(jurisdictions) != 1:
        return False
    [jurisdiction] = jurisdictions
    return (
        jurisdiction in _US_JURISDICTION_NAMES
        or jurisdiction.upper() in US_JURISDICTIONS
    )


def read_submissions(
    document: Document,
    ticker: str,
    cik: int,
    as_of: date,
    *,
    source: SecSource,
    sources: list[SourceRecord],
) -> tuple[Issuer, dict[str, Filing]]:
    data = _Submissions.model_validate(document.data)
    if data.cik != cik or ticker not in data.tickers:
        raise SecError(
            f"SEC submissions do not match ticker {ticker} and CIK {cik:010d}."
        )
    jurisdiction = (data.state_of_incorporation or "").strip().upper()
    if jurisdiction and jurisdiction not in US_JURISDICTIONS:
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
    if not jurisdiction:
        original = max(
            (filing for filing in filings.values() if filing.form == "10-K"),
            key=lambda filing: (filing.period_end, filing.filed_on, filing.accession),
            default=None,
        )
        if original is not None:
            cover = source.get_raw(original.url)
            sources.append(cover.source)
            if _us_filing_jurisdiction(cover, cik):
                return issuer, filings
        raise SecError(
            "Could not verify a U.S. incorporation jurisdiction from SEC filings."
        )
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
    fy: int | None = None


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
