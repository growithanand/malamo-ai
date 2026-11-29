# ADR 0001 · SEC financial brief

## Context

The first research question is how a public company's financial performance changed over three fiscal years. The financial workflow needs to produce the same figures on replay and expose the filing behind every reported amount.

## Decision

- Use SEC Submissions to anchor fiscal year ends to original 10-K filings. Use the preceding year end to establish the next start date when the interval is annual. Otherwise, require a unique start across eligible observations. This covers 52- and 53-week fiscal calendars.
- Use entity-wide annual USD facts from standard U.S. GAAP concepts. Join each observation to its 10-K or 10-K/A by accession, form, and filing date. Select the latest eligible filing date. Retain different observations from older filings and suppress results when candidates on the latest date disagree.
- Normalize cash property, plant, and equipment purchases as a positive outflow. Free cash flow subtracts that outflow from operating cash flow. Operating margin and revenue growth retain input evidence IDs and their formulas. Revenue growth requires adjacent fiscal years within the report window.
- Use the same Python calculation and evidence logic in live and offline mode. Keep the network client and renderer at the edges of the workflow.

## Consequences

The approach handles the companies covered by the benchmark without requiring model inference. Issuer-specific tags, short transition years, changes in accounting definitions, and older filings outside the feed can limit coverage. Revenue tag aliases and newer comparative figures can differ for reasons beyond a formal restatement. The report exposes discrepancies and records the chosen evidence. Free cash flow uses cash capital expenditure and excludes noncash acquisitions and financing transactions. [SEC Company Facts coverage](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)
