# COCA COLA CO investigation

**Question** Why did Coca-Cola's operating cash flow fall in 2024?

**Status** Complete | **Filing cutoff** 2025-11-01 | **Run mode** live
**Execution** Finished

## Findings


### Reported facts

- Operating cash flow was $11.599 billion in fiscal 2023. Operating cash flow was $6.805 billion in fiscal 2024. ([`fact:0000021344-25-000011:operating_cash_flow:2023-12-31`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000021344.json>); [`fact:0000021344-25-000011:operating_cash_flow:2024-12-31`](<https://data.sec.gov/api/xbrl/companyfacts/CIK0000021344.json>))

### Calculations (computed by MALAMO)

- Operating cash flow decreased by $4.794 billion from fiscal 2023 to fiscal 2024. (`calc:change:operating_cash_flow:2023-12-31:2024-12-31` = operating_cash_flow for year ending 2024-12-31 - operating_cash_flow for year ending 2023-12-31)

### Management's explanation

- Management explained that the $4,794 million (41%) decrease in net cash provided by operating activities in 2024 was primarily driven by the $6.0 billion IRS Tax Litigation Deposit, unfavorable foreign currency exchange rate fluctuations, higher other tax payments, increased charitable donations, reduced operating cash flows from refranchising bottling operations, and additional annual incentive payments in 2024 due to improved prior-year business performance. ([`doc:0000021344-25-000011:P515`](<https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm#i9dbdca2a3d754daa96efadd0a7b755b5_49>))
  > This decrease was primarily driven by the $6.0 billion IRS Tax Litigation Deposit, an unfavorable impact due to foreign currency exchange rate fluctuations, higher other tax payments, increased charitable donations, and the reduced operating cash flows resulting from the refranchising of our bottling operations. The decrease was also impacted by additional annual incentive payments in the current year due to improved business performance in the prior year.

### Question coverage

- Change in operating cash flow from fiscal 2023 to fiscal 2024: answered (from the question)
- Management's explanation of operating cash flow: answered (from the question)

## Investigation trace

- Run ID: `562a24c3e6d64a94efa23a6bccae4075c6e12d5c1fd4c6878831227aae78228f` (adaptive-research-v3, adaptive-next-action-v3).
- Stopped: answered; collection ended by model finished.
- Generation attempts: 3 of 4; tool invocations: 2 of 5; time: 9.7 s of 60 s; SEC reads: 4 (4 upstream requests).
- A1 **annual_financials** (ok, 3 new evidence) | Retrieve reported operating cash flow for fiscal 2023 and 2024 and its year-over-year change.
- A2 **filing_search** (ok, 4 new evidence) | Search the 2024 10-K MD&amp;A for management's explanation of the decrease in operating cash flow in 2024.

## Research tools chosen by the Gemini research agent

1. **research** (complete) | Retrieve reported operating cash flow for fiscal 2023 and 2024 and its year-over-year change.
2. **ask** (complete) | Search the 2024 10-K MD&amp;A for management's explanation of the decrease in operating cash flow in 2024.

## Changes in financial figures

- **Operating cash flow** 11,599.00 million USD for 2023-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm>)
  to 6,805.00 million USD for 2024-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm>)
  (-4,794.00 million USD).

## COCA COLA CO filing research

**Question** operating activities cash flow 2024 2023

**Status** Complete | **Filing cutoff** 2025-11-01 | **Run mode** live

[Form 10-K for the fiscal year ended 2024-12-31](<https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm>) | Filed 2025-02-20

### SEC filing excerpts

**[P515] Item 7. Management's Discussion and Analysis**

> Net cash provided by operating activities for the years ended December 31, 2024 and 2023 was $6,805 million and $11,599 million, respectively, a decrease of $4,794 million, or 41%. This decrease was primarily driven by the $6.0 billion IRS Tax Litigation Deposit, an unfavorable impact due to foreign currency exchange rate fluctuations, higher other tax payments, increased charitable donations, and the reduced operating cash flows resulting from the refranchising of our bottling operations. The decrease was also impacted by additional annual incentive payments in the current year due to improved business performance in the prior year.

**[P554] Item 7. Management's Discussion and Analysis**

> 3We calculated estimated interest payments for our long-term debt based on the applicable rates and payment dates. For our variable-rate debt, we have assumed the December 31, 2024 rate for all periods presented. We expect to fund such interest payments with cash flows from operating activities and/or short-term borrowings.

**[P500] Item 7. Management's Discussion and Analysis**

> We believe our ability to generate cash flows from operating activities is one of the fundamental strengths of our business. Refer to the heading “Cash Flows from Operating Activities” below. The Company does not typically raise capital through the issuance of stock. Instead, we use debt financing to lower our overall cost of capital and increase our return on shareowners’ equity. Refer to the heading “Cash Flows from Financing Activities” below. We have a history of borrowing funds both domestically and internationally at reasonable interest rates, and we expect to be able to continue to borrow funds at reasonable rates over the long term. Our debt financing also includes the use of a commercial paper program.

**[P505] Item 7. Management's Discussion and Analysis**

> The cash received from the financial institutions is classified within the operating activities section in our consolidated statement of cash flows.


[P515]: <https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm#i9dbdca2a3d754daa96efadd0a7b755b5_49>
[P554]: <https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm#i9dbdca2a3d754daa96efadd0a7b755b5_49>
[P500]: <https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm#i9dbdca2a3d754daa96efadd0a7b755b5_49>
[P505]: <https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm#i9dbdca2a3d754daa96efadd0a7b755b5_49>
