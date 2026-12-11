"""Gemini token usage, recorded for observability.

Every physical Gemini send from the workspace, from Explore or Research, is
recorded after it completes: the provider-reported tokens (thinking included)
and an estimated cost where the model's rates are known. The ledger restricts
nothing. Spending limits belong to the provider account; the only check here
is the size of a single Explore request, made before it is sent.

A request whose usage is unknown (a timeout, a dropped connection or missing
usage metadata) is recorded with its worst-case estimate and status
"unknown", never as zero. A provider rejection with an HTTP status generated
nothing and is recorded as "rejected".
"""

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

from malamo.evidence import ModelUsage

type Surface = Literal["explore", "research"]

LOGGER = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gemini_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    surface TEXT NOT NULL,
    conversation_id TEXT,
    model TEXT NOT NULL,
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    estimated_tokens INTEGER NOT NULL,
    charged_tokens INTEGER NOT NULL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    thinking_tokens INTEGER,
    total_tokens INTEGER,
    estimated_cost_usd TEXT
);
CREATE INDEX IF NOT EXISTS gemini_requests_day ON gemini_requests (created_at);
CREATE INDEX IF NOT EXISTS gemini_requests_conversation
    ON gemini_requests (conversation_id);
"""


class UsageError(Exception):
    """The usage ledger cannot be read or written."""


@dataclass(frozen=True)
class Limits:
    """Per-request bounds for Explore and the context it sends to Gemini."""

    request_tokens: int = 24_000
    explore_output_tokens: int = 1_600
    context_tokens: int = 4_000
    context_turns: int = 12

    def __post_init__(self) -> None:
        for name, value in vars(self).items():
            if value < 0:
                raise ValueError(f"{name} cannot be negative.")


class RequestTooLarge(Exception):
    """One request would exceed the per-request token ceiling."""


def charged_tokens(usage: ModelUsage | None) -> int | None:
    """Tokens billed for a completed request, thinking included, or None."""
    if usage is None:
        return None
    if usage.total_tokens is not None:
        return usage.total_tokens
    if usage.input_tokens is None or usage.output_tokens is None:
        return None
    return usage.input_tokens + usage.output_tokens + (usage.thinking_tokens or 0)


def day_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


class UsageLedger:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with (
                closing(sqlite3.connect(self.path, timeout=10)) as connection,
                connection,
            ):
                connection.row_factory = sqlite3.Row
                connection.executescript(_SCHEMA)
                yield connection
        except (OSError, sqlite3.Error) as exc:
            raise UsageError("Cannot access the Gemini usage ledger.") from exc

    def record(
        self,
        *,
        surface: Surface,
        model: str,
        stage: str,
        estimated_tokens: int,
        usage: ModelUsage | None,
        cost: Decimal | None = None,
        rejected: bool = False,
        conversation_id: str | None = None,
    ) -> None:
        charged = 0 if rejected else charged_tokens(usage)
        status = "rejected" if rejected else "unknown" if charged is None else "settled"
        with self._open() as connection:
            connection.execute(
                """
                INSERT INTO gemini_requests (
                    created_at, surface, conversation_id, model, stage, status,
                    estimated_tokens, charged_tokens, input_tokens, output_tokens,
                    thinking_tokens, total_tokens, estimated_cost_usd
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    datetime.now(UTC).isoformat(),
                    surface,
                    conversation_id,
                    model,
                    stage,
                    status,
                    estimated_tokens,
                    estimated_tokens if charged is None else charged,
                    usage.input_tokens if usage else None,
                    usage.output_tokens if usage else None,
                    usage.thinking_tokens if usage else None,
                    usage.total_tokens if usage else None,
                    None if cost is None else str(cost),
                ),
            )

    def requests_today(self) -> int:
        """Gemini requests recorded since midnight UTC, by every process."""
        with self._open() as connection:
            (count,) = connection.execute(
                "SELECT COUNT(*) FROM gemini_requests WHERE created_at >= ?",
                (day_start().isoformat(),),
            ).fetchone()
        return count

    def summary(self) -> dict[str, object]:
        """Today's usage by surface and outcome, for engineering analysis."""
        start = day_start()
        with self._open() as connection:
            rows = connection.execute(
                """
                SELECT surface, status, COUNT(*) AS requests,
                       COALESCE(SUM(charged_tokens), 0) AS tokens,
                       COALESCE(SUM(thinking_tokens), 0) AS thinking,
                       SUM(estimated_cost_usd IS NULL) AS unpriced
                FROM gemini_requests WHERE created_at >= ?
                GROUP BY surface, status ORDER BY surface, status
                """,
                (start.isoformat(),),
            ).fetchall()
            costs = connection.execute(
                "SELECT estimated_cost_usd FROM gemini_requests "
                "WHERE created_at >= ? AND estimated_cost_usd IS NOT NULL",
                (start.isoformat(),),
            ).fetchall()
        return {
            "day_started": start.isoformat(),
            "day_ends": (start + timedelta(days=1)).isoformat(),
            "tokens": sum(int(row["tokens"]) for row in rows),
            # Only requests to models with known rates are priced.
            "estimated_cost_usd": str(
                sum((Decimal(row[0]) for row in costs), Decimal(0))
            ),
            "breakdown": [dict(row) for row in rows],
        }


@dataclass(frozen=True)
class UsageMeter:
    """Records one caller's Gemini sends: a surface and, for Explore, a chat."""

    ledger: UsageLedger
    surface: Surface
    conversation_id: str | None = None
    request_limit: int | None = None

    def admit(self, tokens: int) -> None:
        if self.request_limit is not None and tokens > self.request_limit:
            raise RequestTooLarge(
                "This message needs more context than one request allows. "
                "Ask a shorter question or start a new chat."
            )

    def record(
        self,
        model: str,
        stage: str,
        estimated_tokens: int,
        usage: ModelUsage | None,
        *,
        cost: Decimal | None = None,
        rejected: bool = False,
    ) -> None:
        # Tracking must never fail a request that has already run.
        try:
            self.ledger.record(
                surface=self.surface,
                model=model,
                stage=stage,
                estimated_tokens=estimated_tokens,
                usage=usage,
                cost=cost,
                rejected=rejected,
                conversation_id=self.conversation_id,
            )
        except UsageError:
            LOGGER.exception("Could not record Gemini usage")
