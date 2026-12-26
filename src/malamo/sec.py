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
from difflib import SequenceMatcher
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


class SecUnavailable(SecError):
    """SEC could not be reached or returned an error response."""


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
                    raise SecUnavailable(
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
            raise SecUnavailable(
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
    # SEC titles often drop the apostrophe: "Lowe's" is "LOWES COMPANIES INC".
    joined = re.sub(r"(?<=\w)['’](?=s\b)", "", value.casefold())
    words = re.findall(r"[^\W_]+", joined)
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


# A display label such as "Ford Motor Co (F)": a name with its ticker.
_LABELLED = re.compile(
    r"^(?P<name>.*\S)\s*\((?P<ticker>[A-Za-z0-9][A-Za-z0-9.-]{0,19})\)$"
)


def _names_agree(given: str, title: str) -> bool:
    """Whether a name and a directory title describe the same issuer."""
    given, title = _company_name(given), _company_name(title)
    return bool(given) and (
        given == title or title.startswith(given + " ") or given.startswith(title + " ")
    )


def find_company(document: Document, query: str) -> tuple[str, int]:
    entries = [entry for entry in document.data.values() if isinstance(entry, dict)]
    ticker = query.strip().upper().replace(".", "-")
    if any(entry.get("ticker") == ticker for entry in entries):
        return ticker, find_cik(document, ticker)
    if labelled := _LABELLED.match(query.strip()):
        # Accept the label only when its name agrees with the directory's
        # entry for its ticker; never trust either half on its own.
        name = labelled["name"]
        ticker = labelled["ticker"].upper().replace(".", "-")
        titles = [
            entry["title"]
            for entry in entries
            if entry.get("ticker") == ticker and isinstance(entry.get("title"), str)
        ]
        if titles:
            if any(_names_agree(name, title) for title in titles):
                return ticker, find_cik(document, ticker)
            raise SecError(
                f"{query!r} names a different company than ticker {ticker} in the "
                "SEC ticker index. Use the ticker or the company name."
            )
        query = name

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


_DIRECTORY_CACHE: dict[str, list[tuple[Issuer, str]]] = {}


def _directory(document: Document) -> list[tuple[Issuer, str]]:
    """Valid issuers in SEC order with their normalized names, one per CIK."""
    key = document.source.sha256
    if key not in _DIRECTORY_CACHE:
        rows, seen = [], set()
        for entry in document.data.values():
            try:
                row = _TickerEntry.model_validate(entry)
                title = entry["title"]
                issuer = Issuer(ticker=row.ticker, cik=row.cik_str, name=title)
            except (ValidationError, KeyError, TypeError):
                continue
            if issuer.cik not in seen:
                seen.add(issuer.cik)
                rows.append((issuer, _company_name(title)))
        _DIRECTORY_CACHE.clear()
        _DIRECTORY_CACHE[key] = rows
    return _DIRECTORY_CACHE[key]


def browse_issuers(
    document: Document, query: str, *, starts_with: bool = False
) -> list[Issuer]:
    """Every directory issuer matching ``query`` in ranked order, or the whole
    directory in SEC order when the query is empty. With ``starts_with``, only
    issuers whose names begin with ``query``, in SEC order. Each CIK appears
    once, so a page offset into the result never repeats a company."""
    if not query.strip():
        return [issuer for issuer, _ in _directory(document)]
    if starts_with:
        prefix = _company_name(query)
        return [
            issuer
            for issuer, name in _directory(document)
            if prefix and name.startswith(prefix)
        ]
    return rank_issuers(document, query, limit=None)


def rank_issuers(document: Document, query: str, limit: int | None = 8) -> list[Issuer]:
    """Rank SEC directory issuers for an autocomplete query.

    Exact tickers and names come first, then prefixes, then substrings, then
    close spellings of the name. Ties keep the directory's order, which SEC
    sorts roughly by company size.
    """
    ticker_query = query.strip().upper().replace(".", "-")
    name_query = _company_name(query)
    if not ticker_query:
        return []
    words = len(name_query.split())
    compact_query = name_query.replace(" ", "")
    scored: list[tuple[float, int, Issuer]] = []
    for position, (issuer, name) in enumerate(_directory(document)):
        if issuer.ticker == ticker_query:
            score = 100.0
        elif name_query and name == name_query:
            score = 95.0
        elif issuer.ticker.startswith(ticker_query):
            score = 80.0 - len(issuer.ticker)
        elif name_query and name.startswith(name_query):
            score = 70.0
        elif name_query and f" {name_query}" in f" {name}":
            score = 60.0
        elif len(compact_query) >= 4 and compact_query in name.replace(" ", ""):
            score = 55.0
        elif len(name_query) >= 4:
            head = " ".join(name.split()[:words])
            matcher = SequenceMatcher(None, name_query, head)
            if matcher.real_quick_ratio() < 0.8 or matcher.quick_ratio() < 0.8:
                continue
            ratio = matcher.ratio()
            if ratio < 0.8:
                continue
            score = 40.0 * ratio
        else:
            continue
        scored.append((-score, position, issuer))
    scored.sort(key=lambda item: item[:2])
    return [issuer for _, _, issuer in scored[:limit]]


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
