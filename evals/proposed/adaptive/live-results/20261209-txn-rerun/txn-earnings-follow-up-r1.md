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
- Free cash flow was $1.349 billion in fiscal 2023. Free cash flow was $1.498 billion in fiscal 2024. Free cash flow increased by $149.0 million from fiscal 2023 to fiscal 2024. (`calc:free_cash_flow:2023-12-31` = operating cash flow - cash capital expenditure; `calc:free_cash_flow:2024-12-31` = operating cash flow - cash capital expenditure; `calc:change:free_cash_flow:2023-12-31:2024-12-31` = free_cash_flow for year ending 2024-12-31 - free_cash_flow for year ending 2023-12-31)

### Management's explanation

- Management defined free cash flow as operating cash flow minus capital expenditures and reported $1.50 billion in 2024 free cash flow after investing $4.82 billion in capital expenditures. ([`doc:0000097476-25-000007:P167`](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>); [`doc:0000097476-25-000007:P141`](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>))
  > Free cash flow was calculated by subtracting capital expenditures from the most directly comparable GAAP measure, cash flows from operating activities (also referred to as cash flow from operations).
- Management stated that 2024 operating cash flow decreased by $102 million due to lower net income, partially offset by lower cash used for working capital, and included a $588 million CHIPS Act investment tax credit cash benefit. ([`doc:0000097476-25-000007:P162`](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>))
  > Cash flows from operating activities for 2024 were $6.32 billion, a decrease of $102 million due to lower net income, partially offset by lower cash used for working capital.

### Interpretation

- Because operating cash flow decreased by -$102,000,000 while capital expenditures decreased by -$251,000,000, the larger reduction in capital spending more than offset the operating cash flow decline and resulted in free cash flow increasing by +$149,000,000. This inference is limited to the arithmetic relationship between the two components. (`calc:change:operating_cash_flow:2023-12-31:2024-12-31` = operating_cash_flow for year ending 2024-12-31 - operating_cash_flow for year ending 2023-12-31; `calc:change:capital_expenditure:2023-12-31:2024-12-31` = capital_expenditure for year ending 2024-12-31 - capital_expenditure for year ending 2023-12-31; `calc:change:free_cash_flow:2023-12-31:2024-12-31` = free_cash_flow for year ending 2024-12-31 - free_cash_flow for year ending 2023-12-31)
  - Verified: Operating cash flow decreased by $102.0 million from fiscal 2023 to fiscal 2024. (-102,000,000 USD; calc:change:operating\_cash\_flow:2023-12-31:2024-12-31)
  - Verified: Cash capital expenditure decreased by $251.0 million from fiscal 2023 to fiscal 2024. (-251,000,000 USD; calc:change:capital\_expenditure:2023-12-31:2024-12-31)
  - Verified: Free cash flow increased by $149.0 million from fiscal 2023 to fiscal 2024. (149,000,000 USD; calc:change:free\_cash\_flow:2023-12-31:2024-12-31)

### Question coverage

- Change in net income from fiscal 2023 to fiscal 2024: answered (from the question)
- Change in cash capital expenditure from fiscal 2023 to fiscal 2024: answered (from the question)
- Change in free cash flow from fiscal 2023 to fiscal 2024: answered (from the question)
- Management's explanation of net income and cash capital expenditure and free cash flow: partial (from the question). The final answer marked this part as incomplete.

### Unknowns

- Management's specific explanation for what caused the decline in net income from fiscal 2023 to fiscal 2024 was not present in the retrieved MD&amp;A passages.

### Limitations

- The retrieved MD&amp;A passages explain free cash flow and operating cash flow drivers, but do not include the income statement discussion explaining the causes of the net income decline.

## Investigation trace

- Run ID: `2a028387b557b1b5afdf997da73125392e5de380c8a81c0a84e247d8711b8b84` (adaptive-research-v3, adaptive-next-action-v3).
- Stopped: answered; collection ended by attempt reserve.
- Generation attempts: 4 of 4; tool invocations: 2 of 5; time: 21.3 s of 60 s; SEC reads: 4 (4 upstream requests).
- A1 **annual_financials** (ok, 12 new evidence) | Retrieve net income, operating cash flow, capital expenditure, and free cash flow for fiscal 2023 and 2024.
- A2 **filing_search** (ok, 4 new evidence) | Search MD&amp;A in the 2024 10-K for management's explanation of the net income decline and capital expenditure's effect on free cash flow.

## Research tools chosen by the Gemini research agent

1. **research** (complete) | Retrieve net income, operating cash flow, capital expenditure, and free cash flow for fiscal 2023 and 2024.
2. **ask** (complete) | Search MD&amp;A in the 2024 10-K for management's explanation of the net income decline and capital expenditure's effect on free cash flow.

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

## TEXAS INSTRUMENTS INC filing research

**Question** Search MD&amp;A in the 2024 10-K for management's explanation of the net income decline and capital expenditure's effect on free cash flow.

**Status** Complete | **Filing cutoff** 2025-11-01 | **Run mode** live

[Form 10-K for the fiscal year ended 2024-12-31](<https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>) | Filed 2025-02-14

### SEC filing excerpts

**[P162] Item 7. Management's Discussion and Analysis**

> Our primary source of liquidity is cash flow from operations. Additional sources of liquidity are cash and cash equivalents, short-term investments and access to debt markets. We also have a variable-rate, revolving credit facility. As of December 31, 2024, our credit facility was undrawn, and we had no commercial paper outstanding. Cash flows from operating activities for 2024 were $6.32 billion, a decrease of $102 million due to lower net income, partially offset by lower cash used for working capital. Cash flows from operating activities for 2024 include a cash benefit of $588 million from the U.S. CHIPS and Science Act (CHIPS Act) investment tax credit (ITC) used to reduce income taxes payable.

**[P133] Item 7. Management's Discussion and Analysis**

> We believe that our business model with the combined effect of our four competitive advantages sets TI apart from our peers and will for a long time to come. We will invest to strengthen our competitive advantages, be disciplined in capital allocation and stay diligent in our pursuit of efficiencies. Finally, we will remain focused on the belief that long-term growth of free cash flow per share is the ultimate measure to generate value.

**[P141] Item 7. Management's Discussion and Analysis**

> Our focus on analog and embedded processing allows us to generate strong cash flow from operations. Our cash flow from operations of $6.32 billion underscored the strength of our business model, the quality of our product portfolio and the benefit of 300mm production. Free cash flow was $1.50 billion and represented 9.6% of revenue. During 2024, we invested $3.75 billion in R&amp;D and SG&amp;A, invested $4.82 billion in capital expenditures and returned $5.72 billion to shareholders.

**[P167] Item 7. Management's Discussion and Analysis**

> This MD&amp;A includes references to free cash flow and ratios based on that measure. These are financial measures that were not prepared in accordance with generally accepted accounting principles in the United States (GAAP). Free cash flow was calculated by subtracting capital expenditures from the most directly comparable GAAP measure, cash flows from operating activities (also referred to as cash flow from operations).


[P162]: <https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>
[P133]: <https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>
[P141]: <https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>
[P167]: <https://www.sec.gov/Archives/edgar/data/97476/000009747625000007/txn-20241231.htm>

## Coverage notes

- Unresolved: Management's explanation of net income and cash capital expenditure and free cash flow. The final answer marked this part as incomplete.
- Unknown: Management's specific explanation for what caused the decline in net income from fiscal 2023 to fiscal 2024 was not present in the retrieved MD&amp;A passages.
- The retrieved MD&amp;A passages explain free cash flow and operating cash flow drivers, but do not include the income statement discussion explaining the causes of the net income decline.
