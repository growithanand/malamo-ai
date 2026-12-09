# TEXAS INSTRUMENTS INC investigation

**Question** Texas Instruments' earnings fell in 2024. What did management say caused the decline, and how did capital spending affect its free cash flow?

**Status** Partial | **Filing cutoff** 2025-11-01 | **Run mode** live
**Execution** Finished

## Findings


### Reported facts

- Net income was $6.510 billion in fiscal 2023. Net income was $4.799 billion in fiscal 2024. ([`fact:0000097476-25-000007:net_income:2023-12-31`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000097476.json>); [`fact:0000097476-25-000007:net_income:2024-12-31`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000097476.json>))
- Cash capital expenditure was $5.071 billion in fiscal 2023. Cash capital expenditure was $4.820 billion in fiscal 2024. ([`fact:0000097476-25-000007:capital_expenditure:2023-12-31`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000097476.json>); [`fact:0000097476-25-000007:capital_expenditure:2024-12-31`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000097476.json>))

### Calculations (computed by MALAMO)

- Net income decreased by $1.711 billion from fiscal 2023 to fiscal 2024. (`calc:change:net_income:2023-12-31:2024-12-31` = net_income for year ending 2024-12-31 - net_income for year ending 2023-12-31)
- Cash capital expenditure decreased by $251.0 million from fiscal 2023 to fiscal 2024. (`calc:change:capital_expenditure:2023-12-31:2024-12-31` = capital_expenditure for year ending 2024-12-31 - capital_expenditure for year ending 2023-12-31)

### Question coverage

- Change in net income from fiscal 2023 to fiscal 2024: answered (from the question)
- Change in cash capital expenditure from fiscal 2023 to fiscal 2024: answered (from the question)
- Change in free cash flow from fiscal 2023 to fiscal 2024: unknown (from the question). No validated finding supports this requirement.
- Management's explanation of net income and cash capital expenditure and free cash flow: unknown (from the question). No validated finding supports this requirement.

### Unknowns

- Management's explanation of the decline in net income and the impact of capital spending on free cash flow in the 2024 10-K.

## Investigation trace

- Run ID: `01b7bb55558aebc66eb71bf188f5acfee89e89ae7da11be9c13ea7cedc19f2b6` (adaptive-research-v3, adaptive-next-action-v3).
- Stopped: answered; collection ended by no progress.
- Generation attempts: 4 of 4; tool invocations: 1 of 5; time: 13.2 s of 60 s; SEC reads: 3 (3 upstream requests).
- A1 **annual_financials** (ok, 18 new evidence) | Retrieve reported net income, cash capital expenditure, and computed free cash flow for fiscal 2023 and 2024.

## Research tools chosen by the Gemini research agent

1. **research** (complete) | Retrieve reported net income, cash capital expenditure, and computed free cash flow for fiscal 2023 and 2024.

## Changes in financial figures

- **Cash capital expenditure** 5,071.00 million USD for 2023-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>)
  to 4,820.00 million USD for 2024-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>)
  (-251.00 million USD).
- **Net income** 6,510.00 million USD for 2023-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>)
  to 4,799.00 million USD for 2024-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>)
  (-1,711.00 million USD).
- **Operating cash flow** 6,420.00 million USD for 2023-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>)
  to 6,318.00 million USD for 2024-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>)
  (-102.00 million USD).
- **Operating income** 7,331.00 million USD for 2023-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>)
  to 5,465.00 million USD for 2024-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>)
  (-1,866.00 million USD).
- **Total revenue** 17,519.00 million USD for 2023-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>)
  to 15,641.00 million USD for 2024-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>)
  (-1,878.00 million USD).

## Coverage notes

- Unresolved: Change in free cash flow from fiscal 2023 to fiscal 2024. No validated finding supports this requirement.
- Unresolved: Management's explanation of net income and cash capital expenditure and free cash flow. No validated finding supports this requirement.
- Finding 5 was removed: it presents the free cash flow change ($149.0 million) as an annual amount.
- Unknown: Management's explanation of the decline in net income and the impact of capital spending on free cash flow in the 2024 10-K.
- Collection stopped after consecutive steps added no evidence.
