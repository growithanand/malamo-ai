# MALAMO AI

MALAMO generates a three-year financial brief from SEC filings for a U.S. public company. Each reported figure links to its filing. The JSON report preserves the source observations and formulas behind calculated metrics.

v0.1 covers annual revenue, operating income, net income, operating cash flow, and cash capital expenditure. It calculates revenue growth, operating margin, and free cash flow locally.

## Quick start

Use Python 3.13 and uv 0.13.10. Run these commands from the repository root. [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

```sh
uv sync --locked
uv run --locked --offline malamo research MSFT
uv run --locked --offline malamo research AAPL --format json
```

The offline snapshot covers Microsoft and Apple through November 1, 2025. The default output is Markdown. In JSON, the amounts are in full USD and percentage results are decimal strings to preserve precision. An unavailable value appears as `null` with a reason. [Example Microsoft report](examples/msft-financial-brief.md)

To use an earlier filing cutoff:

```sh
uv run --locked --offline malamo research AAPL --as-of 2025-10-30
```

## Live SEC data

Set an identifying user agent with a contact address you monitor. The SEC endpoints used here are public. [SEC EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) · [SEC automated access guidance](https://www.sec.gov/about/webmaster-frequently-asked-questions)

```powershell
$env:MALAMO_SEC_USER_AGENT = "MALAMO Research contact@your-domain.example"
uv run --locked malamo research MSFT --live
```

If the SEC ticker index is unavailable, supply a known SEC issuer ID. MALAMO checks that the ticker matches the issuer's Submissions record.

```powershell
uv run --locked malamo research MSFT --live --cik 789019 --format json
```

Live mode defaults to today's date and includes filings dated on or before the cutoff. The CLI exits with `0` for a complete report, `3` for a partial report, `1` for failed research, and `2` for invalid usage or local configuration.

## How the report is built

MALAMO resolves the ticker to a Central Index Key, identifies annual periods from SEC Submissions, and matches Company Facts by fiscal dates, currency, and filing accession. It computes metrics in Python, then renders the same report as Markdown or JSON. The JSON includes retrieval dates and source checksums.

Coverage is limited to domestic exchange-listed issuers outside SEC SIC codes 6000–6799 and to standard USD facts from annual filings in the recent Submissions feed. The cutoff applies to filing dates. Historical ticker membership and older Submissions archives are outside the current coverage. The metric selection policy and its limitations are documented in [ADR 0001](docs/decisions/0001-sec-financial-brief.md).

## Verification

```sh
uv run --locked --offline pytest
uv run --locked --offline ruff check .
uv run --locked --offline ruff format --check .
```

The tests use frozen SEC data and a mocked HTTP transport. [Evaluation cases and fixture provenance](docs/evaluation.md) · [Roadmap](ROADMAP.md)
