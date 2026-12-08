"""Freeze the SEC documents an offline benchmark needs.

For each ticker, the script records the SEC company index, the issuer's
Submissions history, Company Facts,
and the latest original 10-K documents available by the cutoff. It selects
filings with the same code the application uses, so the snapshot contains the
filings an investigation would search. Every document is stored gzip-compressed
with the SHA-256 of its uncompressed bytes in ``manifest.json``, the format
``FixtureSecSource`` reads.

It uses the live SEC client and its existing access policy: the
``MALAMO_SEC_USER_AGENT`` contact header, a 0.25-second interval between
requests and bounded retries. It refuses to write into an existing folder, so a
frozen snapshot is never modified.

Example:
  uv run --locked --env-file .env python scripts/capture_sec_fixtures.py \
      --as-of 2025-11-01 --filings 2 \
      --output evals/fixtures/independent-retrieval-filings JNJ XOM NKE DAL LMT
"""

import argparse
import gzip
import json
import sys
from datetime import date
from pathlib import Path

from malamo.questions import locate_annual_filings
from malamo.sec import (
    TICKERS_URL,
    Document,
    RawDocument,
    SecError,
    _json_document,
    company_facts_url,
    open_source,
    submissions_url,
)


class RecordingSource:
    """Pass requests to the live SEC client and keep every response."""

    def __init__(self, source) -> None:
        self.source = source
        self.documents: dict[str, RawDocument] = {}

    def get_raw(self, url: str) -> RawDocument:
        if url not in self.documents:
            self.documents[url] = self.source.get_raw(url)
        return self.documents[url]

    def get(self, url: str) -> Document:
        return _json_document(self.get_raw(url))


def capture(
    tickers: list[str], as_of: date, filings_per_issuer: int, output: Path
) -> dict[str, object]:
    if output.exists():
        raise SecError(f"{output} exists. Frozen snapshots are never modified.")
    names: dict[str, str] = {TICKERS_URL: "company_tickers.json"}
    with open_source("live", None) as live:
        source = RecordingSource(live)
        for ticker in tickers:
            issuer, filings = locate_annual_filings(ticker, source, as_of, [])
            if len(filings) < filings_per_issuer:
                # The current ticker index can map a ticker to a successor
                # registrant that had not filed a 10-K by the cutoff.
                raise SecError(
                    f"{ticker} resolves to {issuer.name} (CIK {issuer.cik}), which "
                    f"has {len(filings)} original 10-K(s) filed by {as_of}; "
                    f"{filings_per_issuer} required."
                )
            prefix = issuer.ticker.lower()
            names[submissions_url(issuer.cik)] = f"{prefix}_submissions.json"
            facts = company_facts_url(issuer.cik)
            source.get_raw(facts)
            names[facts] = f"{prefix}_facts.json"
            for filing in filings[:filings_per_issuer]:
                source.get_raw(filing.url)
                names[filing.url] = f"{prefix}-{filing.period_end.isoformat()}.htm"
    unnamed = sorted(set(source.documents) - set(names))
    if unnamed:
        raise SecError(f"Unexpected documents were requested: {unnamed}")

    output.mkdir(parents=True)
    manifest: dict[str, object] = {"as_of": as_of.isoformat(), "documents": {}}
    for url, name in sorted(names.items(), key=lambda item: item[1]):
        document = source.documents[url]
        (output / f"{name}.gz").write_bytes(gzip.compress(document.content, mtime=0))
        manifest["documents"][url] = {
            "file": name,
            "retrieved_at": document.source.retrieved_at.isoformat(),
            "sha256": document.source.sha256,
        }
    (output / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tickers", nargs="+")
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--filings", type=int, default=2)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if not 1 <= args.filings <= 3:
        parser.error("--filings must be between 1 and 3.")
    try:
        manifest = capture(
            [ticker.upper() for ticker in args.tickers],
            args.as_of,
            args.filings,
            args.output,
        )
    except SecError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Froze {len(manifest['documents'])} documents in {args.output}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
