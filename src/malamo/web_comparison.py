"""Run a two-company comparison for one visitor of the web workspace.

The comparison agent researches through A2A, so each request gets its own A2A
server on a loopback port, with its own token, for as long as the comparison
runs. Nothing outside the machine can reach it.
"""

import asyncio
import re
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from typing import Annotated, Self

import httpx
import uvicorn
from pydantic import BaseModel, ConfigDict, Field, model_validator

from malamo.a2a_client import connect
from malamo.a2a_server import HOST, FilingResearch, create_app
from malamo.agent import semantic_search
from malamo.comparison_agent import ComparisonAgent
from malamo.evidence import Issuer
from malamo.gemini import GeminiBudget, gemini_budget, usage_meter
from malamo.peer_comparison import PeerComparison, display, render_peer_comparison
from malamo.usage import UsageMeter

COMPANY_TIMEOUT = 120.0
_LEGAL_FORM = re.compile(
    r"(?:[,.]?\s+|\s*&\s*)(?:inc|incorporated|corp|corporation|co|company|ltd|plc)\.?$",
    re.I,
)


class SelectedCompany(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticker: Annotated[str, Field(pattern=r"^[A-Z0-9][A-Z0-9.-]{0,19}$")]
    cik: Annotated[int, Field(strict=True, gt=0, le=9_999_999_999)]


class ComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: Annotated[str, Field(min_length=8, max_length=400)]
    companies: Annotated[list[SelectedCompany], Field(min_length=2, max_length=2)]

    @model_validator(mode="after")
    def check_companies(self) -> Self:
        if self.companies[0].cik == self.companies[1].cik:
            raise ValueError("Choose two different companies.")
        return self


def short_name(name: str) -> str:
    """A directory name as a question would write it: "DEERE & CO" as "Deere"."""
    name = _LEGAL_FORM.sub("", re.sub(r"\s*/[A-Z]{2,}/?$", "", name))
    if name != name.upper():
        return name
    return " ".join(
        word.lower()
        if word in {"OF", "AND", "THE"}
        else word
        if len(word) <= 3 or "&" in word
        else word.capitalize()
        for word in name.split()
    )


@asynccontextmanager
async def _serve(research: Callable, token: str) -> AsyncIterator[str]:
    """Serve ``research`` over A2A on a free loopback port and return its URL."""
    with socket.create_server((HOST, 0)) as listener:
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(research, token, port),
                lifespan="off",
                log_level="warning",
                access_log=False,
                timeout_graceful_shutdown=5,
            )
        )
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            yield f"http://{HOST}:{port}"
        finally:
            server.should_exit = True
            await serving


async def _compare(
    question: str,
    issuers: list[Issuer],
    research: Callable,
    on_progress: Callable[[str, str], None],
    api_key: str,
    model: str,
    transport: httpx.BaseTransport | None,
) -> PeerComparison:
    token = token_urlsafe(32)
    async with (
        _serve(research, token) as url,
        httpx.AsyncClient(timeout=COMPANY_TIMEOUT, trust_env=False) as http,
    ):
        client, _, context = await connect(http, url, token)
        agent = ComparisonAgent(
            client,
            context,
            api_key=api_key,
            model=model,
            transport=transport,
            timeout=COMPANY_TIMEOUT,
            on_progress=on_progress,
        )
        return await agent.run(
            question, selected={i.ticker: short_name(i.name) for i in issuers}
        )


def compare_companies(
    question: str,
    issuers: list[Issuer],
    on_progress: Callable[[str, str], None],
    *,
    api_key: str,
    model: str,
    run_store: Path,
    budget: GeminiBudget,
    meter: UsageMeter,
    transport: httpx.BaseTransport | None = None,
    **options,
) -> PeerComparison:
    """Compare two verified issuers. Blocks until both investigations end."""
    # The two investigations are parts of one answer, so their runs are not kept.
    with TemporaryDirectory(
        prefix="comparison-", dir=run_store.parent, ignore_cleanup_errors=True
    ) as folder:

        def research(request, on_event):
            filings = FilingResearch(
                mode="live",
                run_store=Path(folder) / "runs.sqlite",
                api_key=api_key,
                model=model,
                budget=budget,
                transport=transport,
                # Each company has its own embedding budget; the cache is shared.
                semantic=semantic_search(api_key, run_store),
                **options,
            )
            with usage_meter(meter):
                return filings(request, on_event)

        with gemini_budget(budget), usage_meter(meter):
            return asyncio.run(
                _compare(
                    question, issuers, research, on_progress, api_key, model, transport
                )
            )


def comparison_view(comparison: PeerComparison) -> dict[str, object]:
    """What the page shows, without the two full investigations."""
    return {
        **comparison.model_dump(
            mode="json",
            include={
                "question",
                "status",
                "quotes",
                "statements",
                "unanswered",
                "notes",
                "estimated_cost_usd",
            },
        ),
        "companies": [
            {
                "ticker": result.report.issuer.ticker,
                "name": result.report.issuer.name,
                "status": result.status,
            }
            for result in comparison.results
            if result.report and result.report.issuer
        ],
        "rows": [
            {
                "id": row.id,
                "label": row.label,
                "higher": row.higher,
                "figures": [
                    {
                        "ticker": figure.ticker,
                        "value": display(row, figure),
                        "fiscal_year_end": figure.fiscal_year_end.isoformat(),
                        "source_urls": figure.source_urls,
                    }
                    for figure in row.figures
                ],
            }
            for row in comparison.rows
        ],
        "markdown": render_peer_comparison(comparison),
    }
