# MICROSOFT CORP investigation

**Question** Did Microsoft's growth in earnings from fiscal 2024 to fiscal 2025 translate into stronger cash generation, and how did cash capital expenditure affect free cash flow?

**Status** Complete | **Filing cutoff** 2025-11-01 | **Run mode** live
**Execution** Finished

## Findings


### Reported facts

- Net income was $88.136 billion in fiscal 2024. Net income was $101.832 billion in fiscal 2025. ([`fact:0000950170-25-100235:net_income:2024-06-30`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json>); [`fact:0000950170-25-100235:net_income:2025-06-30`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json>))
- Operating cash flow was $118.548 billion in fiscal 2024. Operating cash flow was $136.162 billion in fiscal 2025. ([`fact:0000950170-25-100235:operating_cash_flow:2024-06-30`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json>); [`fact:0000950170-25-100235:operating_cash_flow:2025-06-30`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json>))
- Cash capital expenditure was $44.477 billion in fiscal 2024. Cash capital expenditure was $64.551 billion in fiscal 2025. ([`fact:0000950170-25-100235:capital_expenditure:2024-06-30`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json>); [`fact:0000950170-25-100235:capital_expenditure:2025-06-30`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json>))

### Calculations (computed by MALAMO)

- Net income increased by $13.696 billion from fiscal 2024 to fiscal 2025. (`calc:change:net_income:2024-06-30:2025-06-30` = net_income for year ending 2025-06-30 - net_income for year ending 2024-06-30)
- Operating cash flow increased by $17.614 billion from fiscal 2024 to fiscal 2025. (`calc:change:operating_cash_flow:2024-06-30:2025-06-30` = operating_cash_flow for year ending 2025-06-30 - operating_cash_flow for year ending 2024-06-30)
- Cash capital expenditure increased by $20.074 billion from fiscal 2024 to fiscal 2025. (`calc:change:capital_expenditure:2024-06-30:2025-06-30` = capital_expenditure for year ending 2025-06-30 - capital_expenditure for year ending 2024-06-30)
- Free cash flow was $74.071 billion in fiscal 2024. Free cash flow was $71.611 billion in fiscal 2025. Free cash flow decreased by $2.460 billion from fiscal 2024 to fiscal 2025. (`calc:free_cash_flow:2024-06-30` = operating cash flow - cash capital expenditure; `calc:free_cash_flow:2025-06-30` = operating cash flow - cash capital expenditure; `calc:change:free_cash_flow:2024-06-30:2025-06-30` = free_cash_flow for year ending 2025-06-30 - free_cash_flow for year ending 2024-06-30)

### Interpretation

- Microsoft's earnings growth (+$13,696,000,000 in net income) translated into stronger operating cash generation (+$17,614,000,000 in operating cash flow), but the +$20,074,000,000 increase in cash capital expenditure exceeded the operating cash flow gain, resulting in a -$2,460,000,000 decrease in free cash flow. This interpretation is limited to the reported annual cash flow and earnings figures and does not examine working capital or non-cash drivers. (`calc:change:net_income:2024-06-30:2025-06-30` = net_income for year ending 2025-06-30 - net_income for year ending 2024-06-30; `calc:change:operating_cash_flow:2024-06-30:2025-06-30` = operating_cash_flow for year ending 2025-06-30 - operating_cash_flow for year ending 2024-06-30; `calc:change:capital_expenditure:2024-06-30:2025-06-30` = capital_expenditure for year ending 2025-06-30 - capital_expenditure for year ending 2024-06-30; `calc:change:free_cash_flow:2024-06-30:2025-06-30` = free_cash_flow for year ending 2025-06-30 - free_cash_flow for year ending 2024-06-30)
  - Verified: Net income increased by $13.696 billion from fiscal 2024 to fiscal 2025. (13,696,000,000 USD; calc:change:net\_income:2024-06-30:2025-06-30)
  - Verified: Operating cash flow increased by $17.614 billion from fiscal 2024 to fiscal 2025. (17,614,000,000 USD; calc:change:operating\_cash\_flow:2024-06-30:2025-06-30)
  - Verified: Cash capital expenditure increased by $20.074 billion from fiscal 2024 to fiscal 2025. (20,074,000,000 USD; calc:change:capital\_expenditure:2024-06-30:2025-06-30)
  - Verified: Free cash flow decreased by $2.460 billion from fiscal 2024 to fiscal 2025. (-2,460,000,000 USD; calc:change:free\_cash\_flow:2024-06-30:2025-06-30)

### Question coverage

- Change in net income from fiscal 2024 to fiscal 2025: answered (from the question)
- Change in operating cash flow from fiscal 2024 to fiscal 2025: answered (from the question)
- Change in cash capital expenditure from fiscal 2024 to fiscal 2025: answered (from the question)
- Change in free cash flow from fiscal 2024 to fiscal 2025: answered (from the question)

## Investigation trace

- Run ID: `08c9cf59a69a62c2599e8697760297a3645297aacffdd8371a2213c3072780e1` (adaptive-research-v3, adaptive-next-action-v3).
- Stopped: answered; collection ended by model finished.
- Generation attempts: 3 of 4; tool invocations: 1 of 5; time: 16.2 s of 60 s; SEC reads: 3 (3 upstream requests).
- A1 **annual_financials** (ok, 18 new evidence) | Retrieve net income, operating cash flow, cash capital expenditure, and free cash flow for fiscal 2024 and fiscal 2025.

## Research tools chosen by the Gemini research agent

1. **research** (complete) | Retrieve net income, operating cash flow, cash capital expenditure, and free cash flow for fiscal 2024 and fiscal 2025.

## Changes in financial figures

- **Cash capital expenditure** 44,477.00 million USD for 2024-06-30 [10-K](<https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm>)
  to 64,551.00 million USD for 2025-06-30 [10-K](<https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm>)
  (+20,074.00 million USD).
- **Net income** 88,136.00 million USD for 2024-06-30 [10-K](<https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm>)
  to 101,832.00 million USD for 2025-06-30 [10-K](<https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm>)
  (+13,696.00 million USD).
- **Operating cash flow** 118,548.00 million USD for 2024-06-30 [10-K](<https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm>)
  to 136,162.00 million USD for 2025-06-30 [10-K](<https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm>)
  (+17,614.00 million USD).
- **Operating income** 109,433.00 million USD for 2024-06-30 [10-K](<https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm>)
  to 128,528.00 million USD for 2025-06-30 [10-K](<https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm>)
  (+19,095.00 million USD).
- **Total revenue** 245,122.00 million USD for 2024-06-30 [10-K](<https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm>)
  to 281,724.00 million USD for 2025-06-30 [10-K](<https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm>)
  (+36,602.00 million USD).
