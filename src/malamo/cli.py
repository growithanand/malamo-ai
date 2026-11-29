import argparse
import os
import re
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import httpx

from malamo.report import render_markdown
from malamo.research import research
from malamo.sec import FixtureSecSource, LiveSecSource, SecError

EXIT_STATUS = {"complete": 0, "partial": 3, "failed": 1}


def _ticker(value: str) -> str:
    ticker = value.strip().upper().replace(".", "-")
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,14}", ticker):
        raise argparse.ArgumentTypeError("Provide a valid SEC ticker, such as MSFT.")
    return ticker


def _cik(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,10}", value) or int(value) == 0:
        raise argparse.ArgumentTypeError(
            "Provide a positive SEC CIK of up to ten digits."
        )
    return int(value)


def _date(value: str) -> date:
    try:
        cutoff = date.fromisoformat(value)
        if cutoff.isoformat() == value:
            return cutoff
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Use YYYY-MM-DD for the filing cutoff.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="malamo", description="Generate an SEC financial brief."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("research", help="Research one company by ticker.")
    command.add_argument("ticker", type=_ticker)
    modes = command.add_mutually_exclusive_group()
    modes.add_argument(
        "--offline",
        dest="mode",
        action="store_const",
        const="offline",
        help="Read frozen SEC fixtures (default).",
    )
    modes.add_argument(
        "--live",
        dest="mode",
        action="store_const",
        const="live",
        help="Fetch current SEC data.",
    )
    command.set_defaults(mode="offline")
    command.add_argument(
        "--cik", type=_cik, help="Use a known SEC issuer ID for this ticker."
    )
    command.add_argument(
        "--as-of", type=_date, help="Include filings through this date (YYYY-MM-DD)."
    )
    command.add_argument("--format", choices=("markdown", "json"), default="markdown")
    command.add_argument("--fixture-dir", type=Path, default=Path("tests/fixtures/sec"))
    args = parser.parse_args(argv)

    if args.mode == "live":
        user_agent = os.environ.get("MALAMO_SEC_USER_AGENT", "").strip()
        if not user_agent or not user_agent.isascii() or not user_agent.isprintable():
            command.error(
                "Set MALAMO_SEC_USER_AGENT to an identifying name and contact."
            )
        as_of = args.as_of or date.today()
        if as_of > date.today():
            command.error("The filing cutoff must be today or earlier.")
        with httpx.Client(
            headers={"User-Agent": user_agent}, timeout=httpx.Timeout(10)
        ) as client:
            report = research(
                args.ticker, LiveSecSource(client), as_of, "live", cik=args.cik
            )
    else:
        try:
            source = FixtureSecSource(args.fixture_dir)
        except SecError as exc:
            command.error(str(exc))
        as_of = args.as_of or source.manifest.as_of
        if as_of > source.manifest.as_of:
            command.error(f"The offline snapshot runs through {source.manifest.as_of}.")
        report = research(args.ticker, source, as_of, "offline", cik=args.cik)

    if args.format == "json":
        sys.stdout.write(report.model_dump_json(indent=2) + "\n")
    else:
        sys.stdout.write(render_markdown(report))
    return EXIT_STATUS[report.status]


if __name__ == "__main__":
    raise SystemExit(main())
