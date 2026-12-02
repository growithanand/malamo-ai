import asyncio
import sys
from pathlib import Path

import pytest

from malamo.questions import answer_question
from malamo.sec import FixtureSecSource

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "sec"


def test_stdio_tool_returns_the_same_evidence_as_filing_research():
    mcp = pytest.importorskip("mcp")
    stdio = pytest.importorskip("mcp.client.stdio")

    async def verify():
        command = stdio.StdioServerParameters(
            command=sys.executable,
            args=["-m", "malamo.mcp_server", "--fixture-dir", str(FIXTURES)],
            cwd=ROOT,
        )
        async with mcp.Client(command, read_timeout_seconds=10) as client:
            [tool] = (await client.list_tools()).tools
            assert tool.name == "ask_filing"
            assert tool.annotations.read_only_hint
            assert tool.output_schema is not None
            question = "What does Apple sell?"
            response = await client.call_tool(
                tool.name, {"company": "AAPL", "question": question}
            )
            expected_source = FixtureSecSource(FIXTURES)
            expected = answer_question(
                "AAPL",
                question,
                expected_source,
                expected_source.manifest.as_of,
                "offline",
            )
            assert not response.is_error
            assert response.structured_content == expected.model_dump(mode="json")

            unsupported = await client.call_tool(
                tool.name,
                {
                    "company": "AAPL",
                    "question": "Which Apple personal computers support satellite messaging?",
                },
            )
            assert not unsupported.is_error
            assert unsupported.structured_content["status"] == "partial"
            assert unsupported.structured_content["passages"] == []

            bad_cutoff = await client.call_tool(
                tool.name,
                {"company": "AAPL", "question": question, "as_of": "2025-11-02"},
            )
            assert bad_cutoff.is_error
            assert "2025-11-01" in bad_cutoff.content[0].text

    asyncio.run(verify())
