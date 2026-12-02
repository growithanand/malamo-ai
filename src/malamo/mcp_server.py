import argparse
from datetime import date
from pathlib import Path
from typing import Annotated

from pydantic import StringConstraints

from malamo.evidence import FilingAnswer, Mode
from malamo.questions import answer_question
from malamo.sec import FixtureSecSource, SecError, open_source


def create_server(fixture_dir: Path, mode: Mode = "offline"):
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations

    server = MCPServer("MALAMO")

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=(mode == "live"),
        ),
    )
    def ask_filing(
        company: Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
        ],
        question: Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)
        ],
        as_of: date | None = None,
    ) -> FilingAnswer:
        """Find excerpts and SEC citations for a question about a company's latest eligible 10-K."""
        try:
            with open_source(mode, fixture_dir) as source:
                latest = (
                    source.manifest.as_of
                    if isinstance(source, FixtureSecSource)
                    else date.today()
                )
                cutoff = as_of or latest
                if cutoff > latest:
                    raise ToolError(f"The filing cutoff must be on or before {latest}.")
                return answer_question(company, question, source, cutoff, mode)
        except SecError as exc:
            raise ToolError(str(exc)) from exc

    return server


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Serve MALAMO filing questions over MCP stdio."
    )
    parser.add_argument("--fixture-dir", type=Path, default=Path("tests/fixtures/sec"))
    parser.add_argument(
        "--live",
        action="store_true",
        help="Read public SEC data instead of a snapshot.",
    )
    args = parser.parse_args()
    try:
        server = create_server(args.fixture_dir, "live" if args.live else "offline")
    except ModuleNotFoundError as exc:
        if exc.name != "mcp":
            raise
        parser.error("Install MALAMO with the mcp extra.")
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
