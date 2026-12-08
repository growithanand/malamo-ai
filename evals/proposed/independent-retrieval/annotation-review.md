# Independent retrieval holdout: annotation review

Status: **frozen on 2026-12-09 after independent review. Never run against any retriever.** Checksums are in [freeze.json](freeze.json).

23 active cases across Johnson & Johnson, NIKE, Delta and Lockheed Martin: 20 answerable and 3 insufficient-evidence. 5 Exxon Mobil cases are excluded (see below). There are 52 required evidence groups and 20 optional ones, with 90 options in all; 18 groups accept alternative passages. No required evidence is currently unextracted: the 4 historical extraction gaps were resolved by the parser fix and are kept as disclosure. 1 case has a coverage ceiling below 1 (see below).

## Corrections after independent review (2026-12-08)

Every group was rechecked so that each option independently states the same required fact. Related passages that state a different fact were split into their own groups.

- **Nike inventory comparison.** 'Inventory levels were healthy' is optional and no longer substitutes for the dollar inventory figures, which are required for each year.
- **J&J Innovative Medicine.** Oncology growth (required) and pulmonary hypertension growth (optional) are separate groups. STELARA biosimilar share loss and lower COVID-19 vaccine sales are separate required offsets; ZYTIGA and IMBRUVICA are an optional offset.
- **Lockheed government dependence.** Qualitative reliance (P77 or P78) and appropriation and shutdown risk (P79 or P78) are required. The precise 73% share is optional, because the question asks about risks; appropriations funding (P80) is optional.
- **Nike gross margin.** Lower ASP from discounts and channel mix, higher obsolescence reserves and the lower product-cost offset are three required groups; warehousing and logistics, and Converse and currency, are optional. The P297 product-cost quote was lengthened so it no longer matches the segment EBIT passages P354 and P373, which describe segment margins.
- **Nike Direct.** Dollar revenue ($18.8 billion) and the share (about 42%) are separate required groups. The share is of NIKE Brand revenues, not consolidated revenues; no extracted passage gives a consolidated share.
- **J&J acquisitions.** The Shockwave acquisition, its sales effect (+1.5%) and the V-Wave acquisition are separate required groups. V-Wave is supported only by its in-process R&D expense and is not an alternative for any sales effect.
- **Also split during the same pass.** Delta jet fuel (qualitative dependence required; the 19% share and volatility optional, since P156 does not state them) and Lockheed Aeronautics (F-35 volume, F-16 ramp and the classified-program offset are three required drivers).
- **Delta, after the parser fix.** The passage dumps were regenerated from the frozen filings. `dal-operating-revenue-explanation` gains P259 as an alternative and flat TRASM as optional evidence. `dal-labor-cost-drivers` now has three required groups from P272. `dal-unit-revenue-terminology` is now answerable from the TRASM definition (P392) and the narrative change (P259). The original gaps are kept under `historical_extraction_gaps`, marked resolved, and are not scored.

Schema check: every active case parses as a `RetrievalCase` with evidence groups (`passages` stays an empty list) and is checked by `tests/test_holdout_preparation.py`. No retrieval was run.

## How to review

1. Open the cited filing (the link in each case) or the unranked passage dump created by `scripts/dump_filing_passages.py`. Passage IDs refer to that dump.
2. For each **required** group, check that the group is needed to answer the question and that **every option independently supports the whole group**. An option that states only part of the fact, a related fact, or the same fact at a different scope (for example a different line item, segment or measure) is not an alternative: give it its own group or drop it. **Optional** groups are relevant but not needed; they count toward precision but not recall.
3. Look for supporting passages that are missing. Add one as a further option only if it independently supports the whole group; otherwise record it as a separate group.
4. For each negative, try to find any passage in Items 1, 1A or 7 that answers the question.
5. Tick the box, or write the disagreement under the case. After review, set `annotation_status` to `reviewed` in `questions.json`.

These instructions are kept for the record and for any future holdout; this dataset is frozen and must not be edited.

Annotations were made from the unranked passage dumps. Section headings and filing terms such as 'backlog' were used to find regions to read; no retriever output was consulted. Every quoted phrase is checked by `tests/test_holdout_preparation.py` against the frozen filing, with its section and anchor.

## Extraction gaps (separate from retrieval)

An extraction gap means the answer is in the filing but never becomes a passage. No ranker can retrieve it, so these must be reported apart from retrieval misses.

- **Delta, Item 7 (resolved, kept as disclosure).** At annotation, Delta's running page header 'Item 7. MD&A - <subsection>' ended the section, leaving 11 MD&A passages in the FY2024 10-K. This affected `dal-operating-revenue-explanation`, `dal-labor-cost-drivers` and `dal-unit-revenue-terminology`. The parser fix in d5c084b now extracts 148 MD&A passages, and all four recorded gap quotes (P259, P272, P392) are extracted.
- **Tables (open, not required).** NIKE's wholesale revenue in dollars and Delta's TRASM figures (21.37 vs 21.34 cents) appear only in tables, which the parser skips. No required group depends on them.
- **Scope, not a gap.** Detailed talc proceedings (J&J Note 19) and acquisition dates (J&J Note 18) are in Item 8, which MALAMO does not extract by design.

## Coverage ceiling

For each filing query, the fewest passages that cover every required group were compared with the four-passage budget. Questions were not weakened to fit.

- `lmt-segments-products`: 5 required groups need at least 5 passages; with k = 4 the best possible recall is 0.8.
- Every other case fits within four passages.

## Review decisions (2026-12-09)

- **Delta labour costs.** P250 was removed as an alternative for the required CrowdStrike crew-cost group: it reports those costs within total operating expense, not salaries and related costs. P272 remains. P250 still supports the optional wage summary.
- **Nike sales channels.** P18 (digital platforms and U.S. retail stores) and P21 (digital commerce platforms and retail stores outside the U.S.) each state both digital and physical channels, so they remain alternatives. Their quotes were lengthened to show both.
- **Lockheed government share.** The 73% figure stays optional: the question asks about risks, and the precise share is distinct from qualitative reliance.
- **J&J Innovative Medicine products.** Therapeutic areas (P4) and named key products (P5) each answer what the segment sells and remain alternatives.
- **Delta fuel supply.** Extended supply disruptions (P160) and possible shortages (P161) both state the supply-availability risk and remain one group.
- **V-Wave date.** The date appears only in Note 18 (Item 8, outside extraction). The required group is the 2024 acquisition, which the extracted passages support; the date is not required.
- **Lockheed segments.** The question is kept as written, with a recorded ceiling of 0.8 recall@4, to be reported beside its score.

## Scope and limitations of the review

- The independent review was an annotation and structural review: it checked the evidence groups and alternatives, the counts, the filing scopes and the coverage ceiling. It gave conditional approval, and the conditions are resolved above.
- Annotation was not blind. The questions and annotations were written by someone familiar with MALAMO's ranker code and its development results, and the reviewer saw the annotator's groupings rather than annotating independently. No inter-annotator agreement was measured.
- Annotations come from extracted passages. Evidence only in tables (Nike wholesale dollars, Delta TRASM figures) or in Item 8 (talc proceedings, acquisition dates) is outside scope and not required.
- Three Delta cases (`dal-operating-revenue-explanation`, `dal-labor-cost-drivers`, `dal-unit-revenue-terminology`) depend on the running-header parser fix found during annotation. Their original gaps are kept as historical disclosure.
- 23 cases (20 answerable) give wide confidence intervals; one filing query moves recall by several points.

## Excluded issuer: Exxon Mobil

Excluded before annotation: the current SEC ticker index maps XOM to ExxonMobil Holdings Corp (CIK 2115436), a successor registrant with no original 10-K filed by 2025-11-01. MALAMO resolves tickers with the current index, so it cannot reach Exxon Mobil Corp's 10-Ks for this cutoff. The same lookup affects the live application.

## Cases

### `jnj-reportable-segments` · business_operations

**Q:** What reportable business segments does Johnson & Johnson describe, and what does each segment sell?

Scope: [jnj-2024-12-29.htm](https://www.sec.gov/Archives/edgar/data/200406/000020040625000038/jnj-20241229.htm) · accession 0000200406-25-000038 · period ended 2024-12-29

- **Required: Two segments: Innovative Medicine and MedTech**
  - P3 · business: "organized into two business segments: Innovative Medicine and MedTech"
- **Required: What Innovative Medicine sells**
  - P4 · business: "The Innovative Medicine segment is focused on the following therapeutic areas"
  - P5 · business: "Key products in the Innovative Medicine segment include"
- **Required: What MedTech sells**
  - P11 · business: "broad portfolio of products used in the cardiovascular, orthopaedics, surgery, and vision categories"

- [x] Reviewed.

### `nke-sales-channels` · business_operations

**Q:** Through which sales channels does Nike sell its products to consumers?

Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

- **Required: Wholesale customers and NIKE Direct**
  - P11 · business: "products we sell to our wholesale customers and directly to consumers through our NIKE Direct operations"
- **Required: Types of wholesale accounts**
  - P17 · business: "We sell our products to wholesale accounts in the United States"
- **Required: NIKE Direct digital platforms and retail stores**
  - P18 · business: "sell our products to consumers through various digital platforms, as well as through the following number of retail stores"
  - P21 · business: "digital commerce platforms in over 40 countries, our NIKE Direct and Converse direct to consumer businesses operate the following number of retail stores"

- [x] Reviewed.

### `dal-regional-carriers` · business_operations

**Q:** How does Delta use regional carriers to operate its flights?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

- **Required: Regional carriers feed Delta's network from small and medium-sized markets**
  - P35 · business: "feed traffic to our network by serving passengers primarily in small and medium-sized cities"
- **Required: Capacity purchase arrangements under which Delta controls scheduling, pricing and inventory**
  - P37 · business: "primarily capacity purchase arrangements, under which we control the scheduling"
- **Optional: Delta Connection carriers fly under the DL code**
  - P36 · business: "contractual arrangements with regional carriers to operate aircraft"

- [x] Reviewed.

### `lmt-segments-products` · business_operations

**Q:** Which business segments does Lockheed Martin report, and what kinds of products does each produce?

Scope: [lmt-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/936468/000093646825000009/lmt-20241231.htm) · accession 0000936468-25-000009 · period ended 2024-12-31

- **Required: Four segments**
  - P8 · business: "We operate in four business segments: Aeronautics, Missiles and Fire Control"
  - P242 · management_discussion: "We operate in four business segments: Aeronautics, Missiles and Fire Control"
- **Required: Aeronautics products**
  - P9 · business: "Aeronautics is engaged in the research, design, development, manufacture"
- **Required: MFC products**
  - P13 · business: "MFC provides air and missile defense systems"
- **Required: RMS products**
  - P18 · business: "RMS designs, manufactures, services and supports various military and commercial helicopters"
- **Required: Space products**
  - P23 · business: "Space is engaged in the research and design, development, engineering and production of satellites"
- *Coverage ceiling: best possible recall@4 is 0.8*

Note: Coverage ceiling: the five required groups (segment list plus four segment descriptions) sit in five different passages, so at most 4 of 5 can be retrieved within the four-passage budget (recall@4 at most 0.8). Recorded rather than weakening the question.

- [x] Reviewed.

### `dal-jet-fuel-risk` · financial_risk

**Q:** What risks does Delta describe from changes in the price and availability of jet fuel?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

- **Required: Results depend on fuel prices; increases could hurt results**
  - P156 · risk_factors: "dependent on the price of aircraft fuel"
  - P157 · risk_factors: "Our results of operations are significantly impacted by changes in the price of aircraft fuel"
- **Optional: Fuel is 19% of operating expense and prices are highly volatile**
  - P157 · risk_factors: "Fuel costs represented 19%, 21% and 24% of our operating expense"
- **Required: Fares may not cover rapid fuel price increases**
  - P159 · risk_factors: "may result in the fare charged not covering that increase"
- **Required: Supply disruptions or shortages**
  - P160 · risk_factors: "Significant extended disruptions in the supply of aircraft fuel"
  - P161 · risk_factors: "could result in shortages in the future"
- **Optional: Purchase contracts give little price protection**
  - P158 · risk_factors: "do not provide material protection against price increases"

Note: Review split: qualitative fuel-price dependence (P156 or P157) is required; the 19% share of operating expense and the volatility detail are optional, since P156 does not state them.

- [x] Reviewed.

### `lmt-government-dependence-risk` · financial_risk

**Q:** What risks does Lockheed Martin describe from depending on U.S. government contracts?

Scope: [lmt-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/936468/000093646825000009/lmt-20241231.htm) · accession 0000936468-25-000009 · period ended 2024-12-31

- **Required: Heavy reliance on U.S. Government contracts; spending cuts could hurt the business**
  - P77 · risk_factors: "We depend heavily on contracts with the U.S. Government"
  - P78 · risk_factors: "We expect to continue to derive most of our sales from work performed under U.S. Government contracts"
- **Required: Appropriation delays, shutdowns and continuing resolutions can disrupt funding**
  - P79 · risk_factors: "If appropriations are delayed or a government shutdown"
  - P78 · risk_factors: "the potential for U.S. Government shutdowns, the use of continuing resolutions"
- **Optional: 73% of 2024 net sales from the U.S. Government**
  - P78 · risk_factors: "We derived 73% of our total consolidated net sales from the U.S. Government in 2024"
- **Optional: Contracts depend on annual appropriations and are partially funded**
  - P80 · risk_factors: "conditioned upon the continuing availability of Congressional appropriations"
- **Optional: Program terminations**
  - P82 · risk_factors: "termination of significant programs or contracts"

Note: Review split: qualitative reliance (P77 or P78) is distinct from the precise 73% share, which is optional because the question asks about risks, not the percentage. P78 supports three groups; that counts as one relevant passage.

- [x] Reviewed.

### `nke-contract-manufacturing-risk` · financial_risk

**Q:** What does Nike say about the risks of relying on independent contract manufacturers outside the United States?

Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

- **Required: Concentrated reliance on contract manufacturers it does not own**
  - P196 · risk_factors: "We rely upon a concentrated amount of contract manufacturers, which we do not own or operate"
  - P195 · risk_factors: "We rely on a concentrated source base of contract manufacturers"
- **Required: Shipment or quality failures could hurt results**
  - P197 · risk_factors: "fail to make timely shipments, do not meet our quality standards"
- **Required: Nearly all footwear and apparel made outside the U.S., with the risks of doing business abroad**
  - P213 · risk_factors: "Nearly all of our athletic footwear and apparel is manufactured outside of the United States"
- **Optional: Currency exposure from manufacturing and selling abroad**
  - P106 · risk_factors: "A majority of our products are manufactured and sold outside of the United States"

- [x] Reviewed.

### `jnj-talc-litigation-risk` · financial_risk

**Q:** What risks does Johnson & Johnson describe in connection with talc litigation?

Scope: [jnj-2024-12-29.htm](https://www.sec.gov/Archives/edgar/data/200406/000020040625000038/jnj-20241229.htm) · accession 0000200406-25-000038 · period ended 2024-12-29

- **Required: Defendant in numerous talc lawsuits with an unpredictable outcome**
  - P94 · risk_factors: "defendant in numerous lawsuits arising out of the use of body powders containing talc"
- **Required: Settlements or judgments could exceed accruals and hurt results**
  - P95 · risk_factors: "potentially in excess of accruals"
- **Optional: Talc charges recorded**
  - P222 · management_discussion: "include charges for talc matters of approximately"

Note: Detailed talc proceedings are in Note 19 (Item 8), which MALAMO does not extract by design. This is a scope limit, not an extraction gap.

- [x] Reviewed.

### `nke-gross-margin-explanation` · management_explanation

**Q:** What did management say drove the change in Nike's gross margin in fiscal 2025?

Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

- **Required: Decrease: lower NIKE Brand ASP from higher discounts and channel mix**
  - P332 · management_discussion: "Lower NIKE Brand ASP (decreasing gross margin approximately 180 basis points)"
  - P297 · management_discussion: "primarily due to higher discounts, changes in channel mix"
- **Required: Decrease: higher inventory obsolescence reserves**
  - P332 · management_discussion: "including higher inventory obsolescence reserves"
  - P297 · management_discussion: "channel mix and higher inventory obsolescence reserves"
- **Required: Offset: lower NIKE Brand product costs**
  - P334 · management_discussion: "Lower NIKE Brand product costs (increasing gross margin approximately 80 basis points)"
  - P297 · management_discussion: "channel mix and higher inventory obsolescence reserves, partially offset by lower product costs"
- **Optional: Offset: lower warehousing and logistics costs**
  - P334 · management_discussion: "Lower warehousing and logistics costs"
- **Optional: Decrease: Converse and foreign exchange**
  - P332 · management_discussion: "Lower gross margin from Converse"

Note: Review split: ASP (discounts and channel mix), obsolescence reserves and the product-cost offset are separate required groups. P297 summarises all three, so one passage can satisfy them; the product-cost phrase was lengthened so it no longer matches the segment EBIT passages P354 and P373, which describe segment margins, not consolidated gross margin.

- [x] Reviewed.

### `dal-operating-revenue-explanation` · management_explanation

**Q:** How did Delta's management explain the change in operating revenue in 2024?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

- **Required: Revenue rose with a 6% capacity increase driven by demand**
  - P248 · management_discussion: "primarily due to a 6% increase in capacity driven by continued strength in demand"
  - P259 · management_discussion: "related to a 6% increase in capacity resulting from continued strength in demand"
- **Optional: CrowdStrike outage reduced revenue**
  - P249 · management_discussion: "direct revenue impact of approximately $380 million"
- **Optional: Unit revenue (TRASM) flat as revenue grew with capacity**
  - P259 · management_discussion: "remained flat as revenues increased at the same rate as capacity"
- *Historical gap (resolved, now P259): Unit revenue stayed flat because revenue grew with capacity*

Note: Updated after the parser fix (d5c084b): P259, the line-item explanation, is now an alternative for the capacity-driven increase, and the flat TRASM statement is optional.

- [x] Reviewed.

### `jnj-innovative-medicine-sales-drivers` · revenue_cost_driver

**Q:** What drove sales growth in Johnson & Johnson's Innovative Medicine segment in 2024?

Scope: [jnj-2024-12-29.htm](https://www.sec.gov/Archives/edgar/data/200406/000020040625000038/jnj-20241229.htm) · accession 0000200406-25-000038 · period ended 2024-12-29

- **Required: Segment sales up 4.0% (5.7% operational)**
  - P177 · management_discussion: "Innovative Medicine segment sales in 2024 were $57.0 billion, an increase of 4.0%"
- **Required: Oncology growth: DARZALEX, ERLEADA, CARVYKTI and launches (+17.7%)**
  - P184 · management_discussion: "Oncology products achieved sales of $20.8 billion in 2024, representing an increase of 17.7%"
- **Required: Offset: STELARA share loss to European biosimilars**
  - P179 · management_discussion: "share loss primarily due to European biosimilar entrants"
- **Required: Offset: lower COVID-19 vaccine sales**
  - P182 · management_discussion: "decline in COVID-19 vaccine revenue"
  - P177 · management_discussion: "the net impact of the Covid-19 Vaccine on the total Innovative Medicine"
- **Optional: Pulmonary hypertension growth (+12.3%)**
  - P186 · management_discussion: "Pulmonary Hypertension products sales were $4.3 billion, representing an increase of 12.3%"
- **Optional: Offset: ZYTIGA loss of exclusivity and IMBRUVICA competition**
  - P185 · management_discussion: "ZYTIGA (abiraterone acetate) due to loss of exclusivity"

Note: Review split: oncology growth is required and pulmonary hypertension growth is optional; neither substitutes for the other. STELARA and COVID-19 vaccine offsets are separate required groups. P177 supports both the segment total and the COVID-19 offset.

- [x] Reviewed.

### `lmt-aeronautics-sales-drivers` · revenue_cost_driver

**Q:** What caused the change in Lockheed Martin's Aeronautics net sales in 2024?

Scope: [lmt-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/936468/000093646825000009/lmt-20241231.htm) · accession 0000936468-25-000009 · period ended 2024-12-31

- **Required: Increase: F-35 volume (+$1.0 billion)**
  - P336 · management_discussion: "higher net sales of $1.0 billion on the F-35 program due to higher volume"
- **Required: Increase: F-16 production ramp (+$210 million)**
  - P336 · management_discussion: "$210 million on the F-16 program due to the ramp up on production"
- **Required: Offset: classified program contract loss**
  - P337 · management_discussion: "classified programs primarily driven by the sales impact of recognizing losses on one contract"

Note: Review split: F-35 volume, the F-16 ramp and the classified-program offset (continued in P337) are separate required drivers.

- [x] Reviewed.

### `dal-labor-cost-drivers` · revenue_cost_driver

**Q:** What were the main drivers of the change in Delta's salaries, wages and benefits expense in 2024?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

- **Required: Pay rate increases: 5% base pay, pilot raises, $19 minimum wage**
  - P272 · management_discussion: "base pay increases for eligible employees of 5% effective June 1, 2024"
- **Required: CrowdStrike-related crew costs**
  - P272 · management_discussion: "additional crew-related costs resulting from the CrowdStrike-caused outage"
- **Required: Higher benefits: healthcare and travel passes**
  - P272 · management_discussion: "Employee benefits increased on higher healthcare expenses"
- **Optional: Summary: higher employee-related costs from wages**
  - P250 · management_discussion: "higher employee-related costs from increased wages"
- *Historical gap (resolved, now P272): Specific drivers of salaries and related costs*

Note: Updated after the parser fix (d5c084b): P272 carries the pay, CrowdStrike crew and benefit drivers as three required groups. P250 was removed as an alternative at review: it reports CrowdStrike crew costs within total operating expense, not salaries and related costs; it still supports the optional wage summary.

- [x] Reviewed.

### `nke-direct-versus-wholesale-paraphrase` · terminology_paraphrase

**Q:** How much of the sneaker maker's revenue comes from selling straight to shoppers rather than through retailers it does not own?

Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

- **Required: NIKE Direct revenue in dollars ($18.8 billion)**
  - P295 · management_discussion: "from $21.5 billion in fiscal 2024 to $18.8 billion in fiscal 2025"
  - P331 · management_discussion: "NIKE Direct revenues were $18.8 billion in fiscal 2025"
- **Required: NIKE Direct share: about 42% of NIKE Brand revenues**
  - P295 · management_discussion: "represented approximately 42% of total NIKE Brand revenues for fiscal 2025"
- **Optional: Wholesale revenue change**
  - P330 · management_discussion: "NIKE Brand wholesale revenues decreased 7% on a reported basis" (also matches P296)

Note: The 42% share is of NIKE Brand revenues, not consolidated revenues, which also include Converse. No extracted passage states a consolidated share. Wholesale dollar revenue appears only in tables.

- [x] Reviewed.

### `lmt-backlog-paraphrase` · terminology_paraphrase

**Q:** How large is Lockheed Martin's pile of contracted work it has not yet delivered?

Scope: [lmt-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/936468/000093646825000009/lmt-20241231.htm) · accession 0000936468-25-000009 · period ended 2024-12-31

- **Required: Backlog $176.0 billion at year-end 2024**
  - P282 · management_discussion: "our backlog was $176.0 billion compared with $160.6 billion"
- **Optional: Backlog growth from F-35 orders**
  - P339 · management_discussion: "Backlog increased in 2024 compared to 2023 primarily due to higher orders on the F-35 program"

- [x] Reviewed.

### `dal-unit-revenue-terminology` · terminology_paraphrase

**Q:** What does Delta mean by total revenue per available seat mile, and how did it change in 2024?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

- **Required: Definition of TRASM**
  - P392 · management_discussion: "TRASM - Total Revenue per ASM. The amount of total revenue earned per ASM"
- **Required: TRASM change in 2024: flat**
  - P259 · management_discussion: "remained flat as revenues increased at the same rate as capacity"
- *Historical gap (resolved, now P392): Definition of TRASM*
- *Historical gap (resolved, now P259): TRASM change in 2024*

Note: The TRASM figures (21.37 vs 21.34 cents; adjusted 19.76 vs 20.10) appear only in tables, which are not extracted. The narrative answer (flat) is extractable; the numbers are not required.

- [x] Reviewed.

### `jnj-loss-of-exclusivity-paraphrase` · terminology_paraphrase

**Q:** How exposed is J&J to cheaper copies of its big drugs once their patents run out?

Scope: [jnj-2024-12-29.htm](https://www.sec.gov/Archives/edgar/data/200406/000020040625000038/jnj-20241229.htm) · accession 0000200406-25-000038 · period ended 2024-12-29

- **Required: Loss of exclusivity typically cuts sales substantially**
  - P69 · risk_factors: "loss of patent exclusivity for a product often is followed by a substantial reduction in sales"
- **Required: STELARA biosimilars expected in 2025**
  - P19 · business: "expects continued launches of biosimilar versions of STELARA"
  - P180 · management_discussion: "expects continued launches of biosimilar versions of STELARA"
- **Optional: Patent challenges from generic and biosimilar makers**
  - P112 · risk_factors: "seeking to manufacture and market generic and biosimilar versions"
- **Optional: DARZALEX patent expiry**
  - P18 · business: "both expire in the United States in 2029"

- [x] Reviewed.

### `nke-inventory-comparison` · multi_evidence

**Q:** Compare what Nike's fiscal 2024 and fiscal 2025 10-Ks say about inventory levels.

Scope: [nke-2024-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018724000044/nke-20240531.htm) · accession 0000320187-24-000044 · period ended 2024-05-31
Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

- **Required: FY2024 10-K: inventories $7.5 billion, down 11%**
  - P303 · management_discussion: "Inventories as of May 31, 2024 were $7.5 billion, a decrease of 11%"
- **Required: FY2025 10-K: inventories $7.5 billion, flat**
  - P298 · management_discussion: "Inventories as of May 31, 2025 were $7.5 billion, flat compared to the prior year"
- **Optional: FY2024 10-K: inventory levels described as healthy**
  - P311 · management_discussion: "our inventory levels were healthy"

Note: Review split: the numerical inventory levels are required for each year; the qualitative 'healthy' description is optional and is not a substitute.

- [x] Reviewed.

### `lmt-f35-share-and-risk` · multi_evidence

**Q:** What share of Lockheed Martin's sales comes from the F-35 program, and what risks does the company tie to that program?

Scope: [lmt-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/936468/000093646825000009/lmt-20241231.htm) · accession 0000936468-25-000009 · period ended 2024-12-31

- **Required: F-35 is 26% of consolidated net sales**
  - P10 · business: "generating 26% of our total consolidated net sales"
  - P85 · risk_factors: "represented 26% of our total consolidated net sales in 2024"
- **Required: Risk: spending cuts or reduced or delayed orders**
  - P85 · risk_factors: "cut spending on this program or reduce or delay planned orders"
- **Required: Risk: execution challenges (suppliers, software, funding, testing, costs)**
  - P86 · risk_factors: "Challenges and risks associated with this program include supplier performance"

- [x] Reviewed.

### `jnj-medtech-acquisitions-effect` · multi_evidence

**Q:** Which MedTech acquisitions did Johnson & Johnson complete in 2024, and how did management say they affected MedTech sales?

Scope: [jnj-2024-12-29.htm](https://www.sec.gov/Archives/edgar/data/200406/000020040625000038/jnj-20241229.htm) · accession 0000200406-25-000038 · period ended 2024-12-29

- **Required: Shockwave acquired on May 31, 2024**
  - P197 · management_discussion: "includes sales from Shockwave Medical (Shockwave) acquired on May 31, 2024"
  - P219 · management_discussion: "Shockwave acquisition which closed on May 31, 2024" (also matches P249)
- **Required: Shockwave effect on MedTech sales (+1.5% from acquisitions)**
  - P191 · management_discussion: "a positive 1.5% primarily related to the Shockwave acquisition"
- **Required: V-Wave acquisition, reported as in-process R&D expense**
  - P229 · management_discussion: "from the V-Wave acquisition in 2024"
  - P211 · management_discussion: "from the V-Wave acquisition in the MedTech business"

Note: Management states a sales effect only for Shockwave. V-Wave is described only through a $0.5 billion in-process R&D expense, not a sales effect. V-Wave's acquisition date is only in Note 18 (Item 8, outside the extracted scope).

- [x] Reviewed.

### `dal-unsupported-seat-pitch` · insufficient_evidence

**Q:** What is the seat pitch of Delta One suites on Delta's Airbus A350 aircraft?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

**Insufficient evidence.** The visible text of the FY2024 10-K never mentions seat pitch, legroom or cabin dimensions. 'A350' appears only in fleet tables, order commitments and XBRL tags, and 'Delta One' only as a product or lounge name. The FY2023 10-K also contains no such terms.

- [x] Reviewed.

### `nke-unsupported-shoe-price` · insufficient_evidence

**Q:** What is the retail price of the Nike Pegasus 41 running shoe in Japan?

Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

**Insufficient evidence.** Neither NIKE 10-K mentions the Pegasus line or any product's retail price in Japan. The only pricing language is the generic risk that Nike 'may need to reduce wholesale or suggested retail prices'.

- [x] Reviewed.

### `lmt-unsupported-employee-award` · insufficient_evidence

**Q:** Which Lockheed Martin engineers received the company's internal innovation award in 2024?

Scope: [lmt-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/936468/000093646825000009/lmt-20241231.htm) · accession 0000936468-25-000009 · period ended 2024-12-31

**Insufficient evidence.** No internal awards or award recipients are named in either Lockheed Martin 10-K. 'Chairman' appears only in the executive officer biographies.

- [x] Reviewed.
