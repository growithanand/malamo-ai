# Apple Inc. investigation

**Question** How did Apple's revenue, operating income and net income change from fiscal 2024 to fiscal 2025?

**Status** Complete | **Filing cutoff** 2025-11-01 | **Run mode** live
**Execution** Finished

## Findings


### Reported facts

- Revenue was $391.035 billion in fiscal 2024. Revenue was $416.161 billion in fiscal 2025. ([`fact:0000320193-25-000079:revenue:2024-09-28`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json>); [`fact:0000320193-25-000079:revenue:2025-09-27`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json>))
- Operating income was $123.216 billion in fiscal 2024. Operating income was $133.050 billion in fiscal 2025. ([`fact:0000320193-25-000079:operating_income:2024-09-28`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json>); [`fact:0000320193-25-000079:operating_income:2025-09-27`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json>))
- Net income was $93.736 billion in fiscal 2024. Net income was $112.010 billion in fiscal 2025. ([`fact:0000320193-25-000079:net_income:2024-09-28`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json>); [`fact:0000320193-25-000079:net_income:2025-09-27`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json>))

### Calculations (computed by MALAMO)

- Revenue increased by $25.126 billion from fiscal 2024 to fiscal 2025. (`calc:change:revenue:2024-09-28:2025-09-27` = revenue for year ending 2025-09-27 - revenue for year ending 2024-09-28)
- Operating income increased by $9.834 billion from fiscal 2024 to fiscal 2025. (`calc:change:operating_income:2024-09-28:2025-09-27` = operating_income for year ending 2025-09-27 - operating_income for year ending 2024-09-28)
- Net income increased by $18.274 billion from fiscal 2024 to fiscal 2025. (`calc:change:net_income:2024-09-28:2025-09-27` = net_income for year ending 2025-09-27 - net_income for year ending 2024-09-28)

### Question coverage

- Change in revenue from fiscal 2024 to fiscal 2025: answered (from the question)
- Change in operating income from fiscal 2024 to fiscal 2025: answered (from the question)
- Change in net income from fiscal 2024 to fiscal 2025: answered (from the question)

## Investigation trace

- Run ID: `d4c55ded635a9b49be52f2a668e219954da5de715cc4baea1926fc1c6aef9151` (adaptive-research-v3, adaptive-next-action-v3).
- Stopped: answered; collection ended by model finished.
- Generation attempts: 2 of 4; tool invocations: 1 of 5; time: 9.6 s of 60 s; SEC reads: 3 (3 upstream requests).
- A1 **annual_financials** (ok, 9 new evidence) | Retrieve Apple's reported revenue, operating income, and net income for fiscal 2024 and fiscal 2025, along with year-over-year changes.

## Research tools chosen by the Gemini research agent

1. **research** (complete) | Retrieve Apple's reported revenue, operating income, and net income for fiscal 2024 and fiscal 2025, along with year-over-year changes.

## Changes in financial figures

- **Net income** 93,736.00 million USD for 2024-09-28 [10-K](<https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm>)
  to 112,010.00 million USD for 2025-09-27 [10-K](<https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm>)
  (+18,274.00 million USD).
- **Operating income** 123,216.00 million USD for 2024-09-28 [10-K](<https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm>)
  to 133,050.00 million USD for 2025-09-27 [10-K](<https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm>)
  (+9,834.00 million USD).
- **Total revenue** 391,035.00 million USD for 2024-09-28 [10-K](<https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm>)
  to 416,161.00 million USD for 2025-09-27 [10-K](<https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm>)
  (+25,126.00 million USD).
