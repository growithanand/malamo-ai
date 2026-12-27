import asyncio
import socket
import threading
from contextlib import nullcontext

import httpx
import pytest
from agent_mocks import SEC_FIXTURES, CountingSource, Policy, evidence, reply

pytest.importorskip("a2a")
pytest.importorskip("google.genai")
pytest.importorskip("langgraph")
pytest.importorskip("uvicorn")

import uvicorn
from a2a.types.a2a_pb2 import ListTasksRequest, TaskState

from malamo.a2a_server import FilingResearch, create_app
from malamo.agent_store import RunStore
from malamo.comparison_agent import (
    ComparisonAgent,
    ComparisonError,
    connect,
    main,
    research_company,
)
from malamo.peer_comparison import (
    ComparisonRow,
    Figure,
    Quote,
    Statement,
    render_peer_comparison,
    statement_issue,
)

TOKEN = "test-token"
URL = "http://127.0.0.1:8513"
QUESTION = "Did Microsoft or Apple turn more of its net income into cash in 2025?"
PLAN = {
    "tasks": [
        {
            "company": name,
            "question": f"What were {name}'s net income and operating cash flow in fiscal 2025?",
        }
        for name in ("Microsoft", "Apple")
    ]
}


def research_policy(payload, turn):
    """Fetch the annual figures, then report the two fiscal 2025 amounts."""
    facts = {
        e["metric"]: e["id"]
        for e in evidence(payload, "reported_fact")
        if ":2025-" in e["id"]
    }
    if not facts:
        return {
            "action": "annual_financials",
            "purpose": "Get net income and operating cash flow.",
            "metrics": ["net_income", "operating_cash_flow"],
        }
    parts = {
        r["requirement_id"]: "operating_cash_flow"
        if "cash" in r["text"].casefold()
        else "net_income"
        for r in payload["requirements"]
    }
    return {
        "action": "finish",
        "purpose": "The figures answer the question.",
        "findings": [
            {
                "kind": "reported_fact",
                "part": metric,
                "text": "The amount is reported in the filing.",
                "evidence_ids": [facts[metric]],
                "requirement_ids": [requirement_id],
            }
            for requirement_id, metric in parts.items()
        ],
        "parts": [
            {"part": metric, "requirement_id": requirement_id, "status": "answered"}
            for requirement_id, metric in parts.items()
        ],
    }


def server(tmp_path, decide=research_policy):
    source = CountingSource(SEC_FIXTURES)
    return FilingResearch(
        mode="live",
        run_store=tmp_path / "runs.sqlite",
        api_key="scripted",
        transport=Policy(decide).transport(),
        sources=lambda mode, fixture_dir: nullcontext(source),
    )


def row_of(payload, measure):
    return next(row for row in payload["rows"] if row["measure"] == measure)


def writer(payload, turn):
    """Plan the split, then answer from the cash conversion row."""
    if "rows" not in payload:
        return PLAN
    row = row_of(payload, "operating cash flow as a share of net income")
    return {
        "statements": [
            {
                "text": "Microsoft turned more of its net income into operating cash.",
                "rows": [{"row_id": row["id"], "higher": row["higher"]}],
            }
        ]
    }


def compare(research, gemini=None, question=QUESTION, companies=None, **options):
    async def run():
        transport = httpx.ASGITransport(create_app(research, TOKEN, 8513))
        async with httpx.AsyncClient(transport=transport, base_url=URL) as http:
            client, _, context = await connect(http, URL, TOKEN)
            if gemini:
                options.update(api_key="scripted", transport=gemini.transport())
            agent = ComparisonAgent(client, context, **options)
            return await agent.run(question, companies)

    return asyncio.run(run())


def test_two_malamo_tasks_become_one_cited_comparison(tmp_path):
    gemini = Policy(writer)
    comparison = compare(server(tmp_path), gemini)

    assert comparison.status == "complete", comparison
    assert [r.ticker for r in comparison.results] == ["MSFT", "AAPL"]
    assert len(gemini.requests) == 2
    [statement] = comparison.statements
    row = next(r for r in comparison.rows if r.id == statement.rows[0].row_id)
    # 136,162 / 101,832 and 111,482 / 112,010 in USD millions.
    assert [str(f.value) for f in row.figures] == ["133.7124", "99.5286"]
    assert row.higher == "MSFT"
    markdown = render_peer_comparison(comparison)
    assert "133.71% (year to 2025-06-30)" in markdown
    assert "https://" in markdown
    assert "different twelve-month periods" in markdown
    assert comparison.estimated_cost_usd > 0
    for result in comparison.results:
        run_id = result.report.agent.run_id
        assert RunStore(tmp_path / "runs.sqlite").exists(run_id)


def test_both_companies_are_researched_at_the_same_time(tmp_path):
    together = threading.Barrier(2, timeout=10)

    def decide(payload, turn):
        if not evidence(payload):
            together.wait()
        return research_policy(payload, turn)

    assert compare(server(tmp_path, decide), Policy(writer)).status == "complete"


def test_one_failed_company_leaves_a_partial_answer_without_a_comparison(tmp_path):
    def decide(payload, turn):
        if "Apple" in payload["objective"]:
            return reply({}, status=400)
        return research_policy(payload, turn)

    gemini = Policy(writer)
    comparison = compare(server(tmp_path, decide), gemini)
    assert comparison.status == "partial"
    assert comparison.statements == [] and comparison.rows == []
    [gap] = comparison.unanswered
    assert gap.startswith("Apple:") and "HTTP 400" in gap
    # Only the plan was requested: there is nothing to compare.
    assert len(gemini.requests) == 1


def test_a_company_malamo_cannot_identify_is_reported_and_its_task_freed():
    research = FilingResearch(fixture_dir=SEC_FIXTURES)
    comparison = compare(
        research, question="How did net income change?", companies=["MSFT", "SAP"]
    )
    assert comparison.status == "partial"
    [gap] = comparison.unanswered
    assert "'SAP' does not identify one company" in gap


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"text": "Microsoft converted 134% of its net income."}, "writes a figure"),
        ({"rows": []}, "cites no figure"),
        ({"rows": [{"row_id": "F99", "higher": "MSFT"}]}, "unknown evidence (F99)"),
        ({"higher": "AAPL"}, "names the wrong company"),
        ({"text": "Apple turned more of its profit into cash."}, "contradicts"),
        ({"text": "Microsoft kept less of its profit as cash."}, "contradicts"),
    ],
)
def test_an_unsupported_statement_is_removed_and_disclosed(tmp_path, change, reason):
    def decide(payload, turn):
        draft = writer(payload, turn)
        if "statements" in draft:
            statement = draft["statements"][0]
            if "higher" in change:
                statement["rows"][0]["higher"] = change["higher"]
            else:
                statement.update(change)
        return draft

    comparison = compare(server(tmp_path), Policy(decide))
    assert comparison.statements == []
    assert comparison.status == "partial"
    [removed] = comparison.removed
    assert reason in removed.reason and removed.text
    assert any(reason in note for note in comparison.notes)
    assert comparison.rows


MSFT_QUOTE = (
    "Cash from operations increased $17.6 billion to $136.2 billion for fiscal "
    "year 2025, primarily due to an increase in cash received from customers"
)


@pytest.mark.parametrize(
    ("text", "issue"),
    [
        ("Microsoft's management cites higher cash received from customers.", None),
        ("Management cites higher cash received from customers.", None),
        (
            "Microsoft received more cash from customers than Apple.",
            "compares the companies without citing a figure",
        ),
    ],
)
def test_one_company_explaining_its_own_change_is_not_a_comparison(text, issue):
    quote = Quote(id="Q1", ticker="MSFT", text=MSFT_QUOTE, url="https://www.sec.gov/")
    names = {"MSFT": "MICROSOFT CORP", "AAPL": "Apple Inc."}
    statement = Statement(text=text, quote_ids=["Q1"])
    assert statement_issue(statement, [], [quote], names) == issue


@pytest.mark.parametrize(
    ("text", "issue"),
    [
        ("Apple attributed its decrease to higher tax payments.", None),
        ("Apple's cash flow was lower, driven by higher tax payments.", None),
        (
            "Apple's cash flow was higher, driven by lower tax payments.",
            "contradicts the cited figures",
        ),
        (
            "Apple's lead is due to higher cash flow than Microsoft's.",
            "contradicts the cited figures",
        ),
    ],
)
def test_a_quoted_reason_is_not_read_as_a_comparison(text, issue):
    quote = Quote(id="Q1", ticker="AAPL", text=MSFT_QUOTE, url="https://www.sec.gov/")
    figures = tuple(
        Figure(ticker=t, fiscal_year_end="2025-06-30", value=v, source_urls=[])
        for t, v in (("MSFT", 2), ("AAPL", 1))
    )
    row = ComparisonRow(
        id="F1",
        metric="operating_cash_flow",
        label="operating cash flow",
        unit="USD",
        figures=figures,
        higher="MSFT",
    )
    names = {"MSFT": "MICROSOFT CORP", "AAPL": "Apple Inc."}
    statement = Statement(
        text=text, rows=[{"row_id": "F1", "higher": "MSFT"}], quote_ids=["Q1"]
    )
    assert statement_issue(statement, [row], [quote], names) == issue


def test_a_request_for_advice_gets_a_plain_refusal(tmp_path):
    def decide(payload, turn):
        return {"action": "abstain", "purpose": "The filings give no advice."}

    comparison = compare(
        server(tmp_path, decide),
        Policy(lambda payload, turn: {"statements": []}),
        question="Should I buy Microsoft or Apple shares?",
        companies=["Microsoft", "Apple"],
    )
    assert comparison.status != "complete"
    first = comparison.unanswered[0]
    assert first.startswith("MALAMO does not give investment advice.")


@pytest.mark.parametrize(
    ("tasks", "reason"),
    [
        (PLAN["tasks"][:1], "exactly two"),
        (
            [PLAN["tasks"][0], {"company": "Tesla", "question": "What did it earn?"}],
            "'Tesla' is not named",
        ),
        (
            [
                PLAN["tasks"][0],
                {"company": "Apple", "question": "Did Apple beat Microsoft in 2025?"},
            ],
            "also asks about Microsoft",
        ),
    ],
)
def test_a_plan_that_changes_the_question_starts_no_research(tmp_path, tasks, reason):
    gemini = Policy(lambda payload, turn: {"tasks": tasks})
    with pytest.raises(ComparisonError, match=reason):
        compare(server(tmp_path), gemini)
    assert not (tmp_path / "runs.sqlite").exists()


def test_figures_are_kept_when_gemini_cannot_write(tmp_path):
    def decide(payload, turn):
        return PLAN if "rows" not in payload else reply({}, status=400)

    comparison = compare(server(tmp_path), Policy(decide))
    assert comparison.status == "partial"
    assert comparison.rows and not comparison.statements
    assert "No written answer: Gemini request failed (HTTP 400)." in comparison.notes


def test_without_gemini_the_figures_are_aligned_offline():
    comparison = compare(
        FilingResearch(fixture_dir=SEC_FIXTURES),
        question="How did net income change?",
        companies=["MSFT", "COST"],
    )
    assert comparison.status == "partial"
    row = next(r for r in comparison.rows if r.metric == "net_margin")
    assert row.higher == "MSFT"
    assert "ran without Gemini" in " ".join(comparison.notes)


def test_two_names_for_one_company_are_refused():
    with pytest.raises(ComparisonError, match="same company"):
        compare(
            FilingResearch(fixture_dir=SEC_FIXTURES),
            question="How did net income change?",
            companies=["MSFT", "Microsoft"],
        )


def test_a_slow_task_times_out_as_a_gap_and_is_cancelled(tmp_path, monkeypatch):
    release = threading.Event()

    def research(client, context, task, on_progress, timeout):
        # Only Apple is meant to run out of time, however slow the machine is.
        limit = timeout if task.company == "Apple" else 60
        return research_company(client, context, task, on_progress, limit)

    monkeypatch.setattr("malamo.comparison_agent.research_company", research)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]

    def decide(payload, turn):
        if "Apple" in payload["objective"]:
            release.wait(60)
        return research_policy(payload, turn)

    async def run():
        # The in-memory transport buffers streams, so this needs a real server.
        app = create_app(server(tmp_path, decide), TOKEN, port)
        running = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
        serving = asyncio.create_task(running.serve())
        while not running.started:
            await asyncio.sleep(0.05)
        async with httpx.AsyncClient() as http:
            client, _, context = await connect(http, f"http://127.0.0.1:{port}", TOKEN)
            agent = ComparisonAgent(
                client,
                context,
                api_key="scripted",
                transport=Policy(writer).transport(),
                timeout=5,
            )
            comparison = await agent.run(QUESTION)
            tasks = await client.list_tasks(ListTasksRequest(), context=context)
        release.set()
        running.should_exit = True
        await serving
        return comparison, {task.status.state for task in tasks.tasks}

    comparison, states = asyncio.run(run())
    assert comparison.status == "partial"
    assert comparison.unanswered == ["Apple: MALAMO did not finish within 5 seconds."]
    assert states == {
        TaskState.TASK_STATE_COMPLETED,
        TaskState.TASK_STATE_CANCELED,
    }


def test_an_unreachable_server_is_explained(monkeypatch, capsys):
    monkeypatch.setenv("MALAMO_A2A_TOKEN", TOKEN)
    arguments = ["Compare them.", "--no-gemini", "--url", "http://127.0.0.1:9"]
    assert main([*arguments, "--company", "MSFT", "--company", "AAPL"]) == 1
    assert "No A2A server answered" in capsys.readouterr().err


def test_a_name_with_an_apostrophe_is_still_checked_against_the_figures(tmp_path):
    rows = compare(server(tmp_path), Policy(writer)).rows
    row = next(r for r in rows if r.metric == "cash_conversion")
    names = {"AAPL": "LOWES COMPANIES INC", "MSFT": "MICROSOFT CORP"}
    statement = Statement(
        text="Lowe's turned more of its net income into cash.",
        rows=[{"row_id": row.id, "higher": "MSFT"}],
    )
    issue = statement_issue(statement, rows, [], names)
    assert issue == "contradicts the cited figures"
