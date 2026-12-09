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

- Management attributed the decrease in operating cash flow primarily to the $6.0 billion IRS Tax Litigation Deposit, unfavorable foreign currency exchange rate fluctuations, higher other tax payments, increased charitable donations, reduced operating cash flows from refranchising bottling operations, and additional annual incentive payments in 2024 due to improved 2023 business performance. ([`doc:0000021344-25-000011:P515`](<https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm#i9dbdca2a3d754daa96efadd0a7b755b5_49>))
  > This decrease was primarily driven by the $6.0 billion IRS Tax Litigation Deposit, an unfavorable impact due to foreign currency exchange rate fluctuations, higher other tax payments, increased charitable donations, and the reduced operating cash flows resulting from the refranchising of our bottling operations. The decrease was also impacted by additional annual incentive payments in the current year due to improved business performance in the prior year.

### Question coverage

- Change in operating cash flow from fiscal 2023 to fiscal 2024: answered (from the question)
- Management's explanation of operating cash flow: answered (from the question)

## Investigation trace

- Run ID: `385cd74468b3211d0b8197f187f46b39d35625a5f36a71fbd22b70c7a1936b89` (adaptive-research-v3, adaptive-next-action-v3).
- Stopped: answered; collection ended by model finished.
- Generation attempts: 3 of 4; tool invocations: 2 of 5; time: 10.3 s of 60 s; SEC reads: 4 (4 upstream requests).
- A1 **annual_financials** (ok, 3 new evidence) | Retrieve Coca-Cola's operating cash flow for fiscal years 2023 and 2024 and the year-over-year change.
- A2 **filing_search** (ok, 4 new evidence) | Search Coca-Cola's 2024 10-K MD&amp;A for management's explanation of the decrease in operating cash flow.

## Research tools chosen by the Gemini research agent

1. **research** (complete) | Retrieve Coca-Cola's operating cash flow for fiscal years 2023 and 2024 and the year-over-year change.
2. **ask** (complete) | Search Coca-Cola's 2024 10-K MD&amp;A for management's explanation of the decrease in operating cash flow.

## Changes in financial figures

- **Operating cash flow** 11,599.00 million USD for 2023-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm>)
  to 6,805.00 million USD for 2024-12-31 [10-K](<https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm>)
  (-4,794.00 million USD).

## COCA COLA CO filing research

**Question** operating cash flow decrease 2024

**Status** Complete | **Filing cutoff** 2025-11-01 | **Run mode** live

[Form 10-K for the fiscal year ended 2024-12-31](<https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm>) | Filed 2025-02-20

### SEC filing excerpts

**[P515] Item 7. Management's Discussion and Analysis**

> Net cash provided by operating activities for the years ended December 31, 2024 and 2023 was $6,805 million and $11,599 million, respectively, a decrease of $4,794 million, or 41%. This decrease was primarily driven by the $6.0 billion IRS Tax Litigation Deposit, an unfavorable impact due to foreign currency exchange rate fluctuations, higher other tax payments, increased charitable donations, and the reduced operating cash flows resulting from the refranchising of our bottling operations. The decrease was also impacted by additional annual incentive payments in the current year due to improved business performance in the prior year.

**[P554] Item 7. Management's Discussion and Analysis**

> 3We calculated estimated interest payments for our long-term debt based on the applicable rates and payment dates. For our variable-rate debt, we have assumed the December 31, 2024 rate for all periods presented. We expect to fund such interest payments with cash flows from operating activities and/or short-term borrowings.

**[P510] Item 7. Management's Discussion and Analysis**

> While the Company believes that it is more likely than not that we will ultimately prevail in this litigation upon appeal, it is possible that all, or some portion of, the adjustments proposed by the IRS and sustained by the Tax Court could ultimately be upheld. In that event, the Company would not receive a refund of the applicable portion or all of the $6.0 billion it paid in response to the IRS invoices issued in September 2024 and the related accrued interest receivable of $103 million as of December 31, 2024. Additionally, the Company would likely be subject to significant additional liabilities for subsequent years, which could have a material adverse impact on the Company’s financial position, results of operations and cash flows.

**[P370] Item 7. Management's Discussion and Analysis**

> Intangible assets acquired in recent transactions are naturally more susceptible to impairment, because they are recorded at fair value based on recent operating plans and macroeconomic conditions present at the time of acquisition. Consequently, if operating results and/or macroeconomic conditions deteriorate shortly after an acquisition, it could result in the impairment of the acquired assets. A deterioration of macroeconomic conditions may not only negatively impact the estimated operating cash flows used in our cash flow models but may also negatively impact other assumptions used in our analyses, including, but not limited to, the discount rates.


[P515]: <https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm#i9dbdca2a3d754daa96efadd0a7b755b5_49>
[P554]: <https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm#i9dbdca2a3d754daa96efadd0a7b755b5_49>
[P510]: <https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm#i9dbdca2a3d754daa96efadd0a7b755b5_49>
[P370]: <https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm#i9dbdca2a3d754daa96efadd0a7b755b5_49>
