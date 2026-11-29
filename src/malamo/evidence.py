from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

Mode = Literal["offline", "live"]
Unit = Literal["USD", "percent"]
Status = Literal["complete", "partial", "failed"]


class Issuer(BaseModel):
    ticker: str
    cik: int
    name: str


class SourceRecord(BaseModel):
    url: str
    retrieved_at: datetime
    sha256: str


class Filing(BaseModel):
    accession: str = Field(pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")
    form: Literal["10-K", "10-K/A"]
    filed_on: date
    period_end: date
    url: str


class Observation(BaseModel):
    issuer_cik: int
    concept: str
    period_start: date
    period_end: date
    unit: Literal["USD"] = "USD"
    original_value: int | Decimal
    normalized_value: int | Decimal
    filing: Filing
    source: SourceRecord

    @property
    def id(self) -> str:
        return (
            f"{self.filing.accession}:{self.concept}:"
            f"{self.period_start}:{self.period_end}:{self.unit}:{self.original_value}"
        )


class Metric(BaseModel):
    value: int | Decimal | None = None
    unit: Unit
    evidence_ids: list[str] = Field(default_factory=list)
    alternative_evidence_ids: list[str] = Field(default_factory=list)
    formula: str | None = None
    note: str | None = None


class FiscalYear(BaseModel):
    start: date | None
    end: date
    metrics: dict[str, Metric]


class FinancialReport(BaseModel):
    schema_version: Literal[1] = 1
    ticker: str
    as_of: date
    mode: Mode
    status: Status = "failed"
    issuer: Issuer | None = None
    fiscal_years: list[FiscalYear] = Field(default_factory=list)
    evidence: dict[str, Observation] = Field(default_factory=dict)
    sources: list[SourceRecord] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
