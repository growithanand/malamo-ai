# Financial brief evaluation

## Reviewed cases

The initial dataset contains a case each for Microsoft and Apple as of November 1, 2025. It records the exact fiscal dates, values from the consolidated income and cash-flow statements, and the source accession. Amounts in `usd_millions` use the filings' presentation scale. Expected free cash flow uses the reported operating cash flow and cash capital expenditure. [Versioned cases](../evals/cases/annual-financials.json) · [Microsoft 2025 10-K](https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm) · [Apple 2025 10-K](https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm)

| Check | Measurement |
| --- | --- |
| Reported values | Match USD value, both fiscal dates, and issuer across 30 expected fact slots. A missing value fails an expected slot. |
| Derived values | Compare six free cash flow values, six operating margins, and four year-over-year growth values to independent calculations from the reviewed inputs. |
| Provenance | Check that evidence identifies the reviewed accession and filing URL, and that each calculated metric references its inputs. |
| Resilience | Check expected results for an unknown ticker, missing USD data, a same-date conflict, a later amendment, zero revenue, a tampered fixture, and mocked SEC failures. |

Run `uv run --locked --offline pytest` from the repository root. The two benchmark issuers establish a regression baseline. Broader issuer coverage calls for cases with different industries, fiscal calendars, and statement conventions.

## Fixture provenance

The fixture manifest links each excerpt to its SEC API URL and capture timestamp. It records a SHA-256 checksum of each checked-in JSON file. Submissions and Company Facts also record the hash of the original retrieved response.

The Submissions excerpts retain issuer identity and annual filing metadata for report ends from 2022 onward that were filed by the cutoff. Company Facts excerpts retain relevant USD observations for those accessions and report ends. The ticker fixture is a two-row excerpt verified against the public SEC ticker index. [Fixture manifest](../tests/fixtures/sec/manifest.json) · [SEC ticker index](https://www.sec.gov/files/company_tickers.json)

Live responses can change as new filings arrive or upstream data is corrected. Frozen fixtures and the dependency lockfile allow offline replay.
