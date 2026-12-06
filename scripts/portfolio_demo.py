import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from malamo.evidence import FilingAnswer, Investigation
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import investigate
from malamo.questions import answer_question
from malamo.report_history import ReportHistoryError, save_report
from malamo.sec import (
    ARCHIVES_ROOT,
    TICKERS_URL,
    FixtureManifest,
    FixtureRecord,
    FixtureSecSource,
    SecError,
    company_facts_url,
    submissions_url,
)

ROOT = Path(__file__).resolve().parents[1]
UPS_REPORT = ROOT / "examples" / "ups-operating-cash-flow.json"
UPS_FIXTURES = ROOT / "evals" / "fixtures" / "unseen-filings"
UPS_CIK = 1090727
QUESTION = "How did Home Depot's operating cash flow change, and what did management say drove the change?"
PRICE_QUESTION = "How much free installation labor does Home Depot include with the purchase of an electric water heater?"


def prepare_demo_snapshot(fixture_dir: Path, directory: Path) -> FixtureSecSource:
    base = FixtureSecSource(fixture_dir)
    ups = FixtureSecSource(UPS_FIXTURES)
    sources = {url: base for url in base.manifest.documents if url != TICKERS_URL}
    ups_documents = {submissions_url(UPS_CIK), company_facts_url(UPS_CIK)}
    sources.update(
        {
            url: ups
            for url in ups.manifest.documents
            if url in ups_documents or url.startswith(f"{ARCHIVES_ROOT}/{UPS_CIK}/")
        }
    )
    records = {}
    for index, (url, source) in enumerate(sources.items()):
        original = source.manifest.documents[url]
        name = f"{index}-{Path(original.file).name}"
        (directory / name).write_bytes(source.get_raw(url).content)
        records[url] = original.model_copy(update={"file": name})

    base_tickers, ups_tickers = base.get(TICKERS_URL), ups.get(TICKERS_URL)
    entries = [
        entry for entry in base_tickers.data.values() if entry["ticker"] != "UPS"
    ]
    entries.extend(
        entry for entry in ups_tickers.data.values() if entry["ticker"] == "UPS"
    )
    content = json.dumps(dict(enumerate(entries))).encode()
    (directory / "company_tickers.json").write_bytes(content)
    records[TICKERS_URL] = FixtureRecord(
        file="company_tickers.json",
        retrieved_at=max(
            base_tickers.source.retrieved_at, ups_tickers.source.retrieved_at
        ),
        sha256=hashlib.sha256(content).hexdigest(),
    )
    manifest = FixtureManifest(
        as_of=min(base.manifest.as_of, ups.manifest.as_of), documents=records
    )
    (directory / "manifest.json").write_text(
        manifest.model_dump_json(), encoding="utf-8"
    )
    return FixtureSecSource(directory)


async def check_mcp(fixture_dir: Path, source: FixtureSecSource) -> FilingAnswer:
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    question = "How does Union Pacific define free cash flow in its latest 10-K?"
    local = answer_question("UNP", question, source, source.manifest.as_of, "offline")
    command = StdioServerParameters(
        command=sys.executable,
        args=["-m", "malamo.mcp_server", "--fixture-dir", str(fixture_dir)],
        cwd=ROOT,
    )
    async with Client(command, read_timeout_seconds=10) as client:
        result = await client.call_tool(
            "ask_filing", {"company": "UNP", "question": question}
        )
    if result.is_error or result.structured_content != local.model_dump(mode="json"):
        raise ValueError("The MCP result differed from the local filing answer.")
    return local


def check_demo(source: FixtureSecSource, report_database: Path) -> None:
    requests = 0

    def timeout(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        raise httpx.ReadTimeout("Simulated planner timeout.", request=request)

    cutoff = source.manifest.as_of
    investigation = investigate(
        "HD",
        QUESTION,
        source,
        cutoff,
        "offline",
        model=DEFAULT_MODEL,
        api_key="demo-key",
        transport=httpx.MockTransport(timeout),
        allow_gemini_with_fixtures=True,
    )
    trace = investigation.planning_trace
    if (
        requests != 1
        or trace is None
        or trace.outcome != "fallback"
        or trace.fallback_reason != "Gemini request timed out."
        or investigation.status != "complete"
        or len(investigation.metric_changes) != 1
        or investigation.metric_changes[0].absolute_change != -1_362_000_000
        or len(investigation.metric_explanations) != 1
    ):
        raise ValueError(
            "The Home Depot investigation did not recover from the simulated timeout."
        )
    price = answer_question("HD", PRICE_QUESTION, source, cutoff, "offline")
    if price.status != "partial" or price.passages:
        raise ValueError("The pricing question should report insufficient evidence.")
    mcp_answer = asyncio.run(check_mcp(source.directory, source))
    if not any(
        "less cash used in investing activities and dividends paid" in p.text
        for p in mcp_answer.passages
    ):
        raise ValueError(
            "The MCP answer did not include Union Pacific's free cash flow definition."
        )
    ups = Investigation.model_validate_json(UPS_REPORT.read_bytes())
    follow_up = answer_question(
        "UPS",
        "What does UPS say about its domestic package business?",
        source,
        ups.as_of,
        "offline",
        cik=UPS_CIK,
    )
    if follow_up.status != "complete" or not follow_up.passages:
        raise ValueError("The saved UPS report needs its annual filing for follow-ups.")
    save_report(report_database, price)
    save_report(report_database, investigation)
    save_report(report_database, ups)

    print("Home Depot: local fallback recovered the cited cash flow answer.")
    print("Home Depot installation price: partial coverage, zero excerpts.")
    print(
        f"Union Pacific: MCP returned the same {len(mcp_answer.passages)} cited excerpts as the local filing tool."
    )
    print(
        f"UPS: saved the Gemini report and verified a cited offline follow-up in {report_database}."
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Prepare the saved reports for the offline MALAMO demo."
    )
    parser.add_argument(
        "--fixture-dir", type=Path, default=ROOT / "evals" / "fixtures" / "full-filings"
    )
    parser.add_argument(
        "--report-database",
        type=Path,
        default=ROOT / "reports" / "portfolio-demo.sqlite",
    )
    parser.add_argument(
        "--serve", action="store_true", help="Open the local workspace server."
    )
    args = parser.parse_args()
    try:
        args.report_database.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(
            prefix="portfolio-fixtures-", dir=args.report_database.resolve().parent
        ) as snapshot:
            source = prepare_demo_snapshot(args.fixture_dir, Path(snapshot))
            check_demo(source, args.report_database)
            if args.serve:
                from malamo.web import main as start_workspace

                start_workspace(
                    [
                        "--offline-only",
                        "--fixture-dir",
                        str(source.directory),
                        "--report-database",
                        str(args.report_database),
                    ]
                )
    except (
        OSError,
        ModuleNotFoundError,
        SecError,
        ReportHistoryError,
        ValueError,
    ) as exc:
        parser.exit(1, f"Could not prepare the demo. {exc}\n")


if __name__ == "__main__":
    main()
