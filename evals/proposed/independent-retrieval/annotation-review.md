# Independent retrieval holdout: annotation review

Status: **annotated, awaiting independent review. Not frozen, and never run against any retriever.**

23 active cases across Johnson & Johnson, NIKE, Delta and Lockheed Martin: 20 answerable and 3 insufficient-evidence. 5 Exxon Mobil cases are excluded (see below). There are 41 required evidence facets and 9 optional ones. 20 facets accept alternative passages. 4 pieces of evidence exist in the filing but are not extracted.

## How to review

1. Open the cited filing (the link in each case) or the unranked passage dump created by `scripts/dump_filing_passages.py`. Passage IDs refer to that dump.
2. For each **required** facet, check that at least one option supports the facet and that the facet is needed to answer the question. **Optional** facets are relevant but not needed. Under the proposed scoring, they would count toward precision but not recall.
3. Look for supporting passages that are missing. Add any you find as further options rather than as new required facets, unless they state a separate fact the question asks for.
4. For each negative, try to find any passage in Items 1, 1A or 7 that answers the question.
5. Tick the box, or write the disagreement under the case. After review, set `annotation_status` to `reviewed` in `questions.json`.

Annotations were made from the unranked passage dumps. Section headings and filing terms such as 'backlog' were used to find regions to read; no retriever output was consulted. Every quoted phrase is checked by `tests/test_holdout_preparation.py` against the frozen filing, with its section and anchor.

## Extraction gaps (separate from retrieval)

An extraction gap means the answer is in the filing but never becomes a passage. No ranker can retrieve it, so these must be reported apart from retrieval misses.

- **Delta, Item 7.** Delta repeats a running header, 'Item 7. MD&A - <subsection>', on every page. The parser reads the first one as an unrecognised item heading and drops everything after it. Only 11 MD&A passages survive from the FY2024 10-K, so Results of Operations, Liquidity and the Glossary are lost. This affects `dal-operating-revenue-explanation` (supporting detail), `dal-labor-cost-drivers` (only a summary sentence survives) and `dal-unit-revenue-terminology`, where no evidence survives at all.
- **Tables.** NIKE's wholesale revenue in dollars and Delta's TRASM figures appear only in tables, which the parser skips.
- **Scope, not a gap.** Detailed talc proceedings (J&J Note 19) and acquisition dates (J&J Note 18) are in Item 8, which MALAMO does not extract by design.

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

- [ ] Reviewed. Disagreements:

### `nke-sales-channels` · business_operations

**Q:** Through which sales channels does Nike sell its products to consumers?

Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

- **Required: Wholesale customers and NIKE Direct**
  - P11 · business: "products we sell to our wholesale customers and directly to consumers through our NIKE Direct operations"
- **Required: Types of wholesale accounts**
  - P17 · business: "We sell our products to wholesale accounts in the United States"
- **Required: NIKE Direct digital platforms and retail stores**
  - P18 · business: "sell our products to consumers through various digital platforms"
  - P21 · business: "direct to consumer businesses operate the following number of retail stores"

- [ ] Reviewed. Disagreements:

### `dal-regional-carriers` · business_operations

**Q:** How does Delta use regional carriers to operate its flights?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

- **Required: Regional carriers feed Delta's network from small and medium-sized markets**
  - P35 · business: "feed traffic to our network by serving passengers primarily in small and medium-sized cities"
- **Required: Capacity purchase arrangements under which Delta controls scheduling, pricing and inventory**
  - P37 · business: "primarily capacity purchase arrangements, under which we control the scheduling"
- **Optional: Delta Connection carriers fly under the DL code**
  - P36 · business: "contractual arrangements with regional carriers to operate aircraft"

- [ ] Reviewed. Disagreements:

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

- [ ] Reviewed. Disagreements:

### `dal-jet-fuel-risk` · financial_risk

**Q:** What risks does Delta describe from changes in the price and availability of jet fuel?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

- **Required: Results depend on volatile fuel prices**
  - P157 · risk_factors: "Fuel costs represented 19%, 21% and 24% of our operating expense"
  - P156 · risk_factors: "dependent on the price of aircraft fuel"
- **Required: Fares may not cover rapid fuel price increases**
  - P159 · risk_factors: "may result in the fare charged not covering that increase"
- **Required: Supply disruptions or shortages**
  - P160 · risk_factors: "Significant extended disruptions in the supply of aircraft fuel"
  - P161 · risk_factors: "could result in shortages in the future"
- **Optional: Purchase contracts give little price protection**
  - P158 · risk_factors: "do not provide material protection against price increases"

- [ ] Reviewed. Disagreements:

### `lmt-government-dependence-risk` · financial_risk

**Q:** What risks does Lockheed Martin describe from depending on U.S. government contracts?

Scope: [lmt-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/936468/000093646825000009/lmt-20241231.htm) · accession 0000936468-25-000009 · period ended 2024-12-31

- **Required: 73% of 2024 sales from the U.S. Government**
  - P78 · risk_factors: "We derived 73% of our total consolidated net sales from the U.S. Government in 2024"
  - P77 · risk_factors: "We depend heavily on contracts with the U.S. Government"
- **Required: Dependence on appropriations and shutdown risk**
  - P80 · risk_factors: "conditioned upon the continuing availability of Congressional appropriations"
  - P79 · risk_factors: "If appropriations are delayed or a government shutdown"
- **Optional: Program terminations**
  - P82 · risk_factors: "termination of significant programs or contracts"

- [ ] Reviewed. Disagreements:

### `nke-contract-manufacturing-risk` · financial_risk

**Q:** What does Nike say about the risks of relying on independent contract manufacturers outside the United States?

Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

- **Required: Concentrated reliance on contract manufacturers it does not own**
  - P196 · risk_factors: "We rely upon a concentrated amount of contract manufacturers, which we do not own or operate"
  - P195 · risk_factors: "We rely on a concentrated source base of contract manufacturers"
- **Required: Shipment or quality failures could hurt results**
  - P197 · risk_factors: "fail to make timely shipments, do not meet our quality standards"
- **Required: Nearly all products made outside the U.S., exposing Nike to foreign risks**
  - P213 · risk_factors: "Nearly all of our athletic footwear and apparel is manufactured outside of the United States"
  - P106 · risk_factors: "A majority of our products are manufactured and sold outside of the United States"

- [ ] Reviewed. Disagreements:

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

- [ ] Reviewed. Disagreements:

### `nke-gross-margin-explanation` · management_explanation

**Q:** What did management say drove the change in Nike's gross margin in fiscal 2025?

Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

- **Required: Decreases: lower ASP from discounts and channel mix, obsolescence reserves**
  - P332 · management_discussion: "Lower NIKE Brand ASP (decreasing gross margin approximately 180 basis points)"
  - P297 · management_discussion: "primarily due to higher discounts, changes in channel mix and higher inventory obsolescence reserves"
- **Required: Offsets: lower product and logistics costs**
  - P334 · management_discussion: "Lower NIKE Brand product costs (increasing gross margin approximately 80 basis points)"
  - P297 · management_discussion: "changes in channel mix and higher inventory obsolescence reserves, partially offset by lower product costs"

- [ ] Reviewed. Disagreements:

### `dal-operating-revenue-explanation` · management_explanation

**Q:** How did Delta's management explain the change in operating revenue in 2024?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

- **Required: Revenue rose on a 6% capacity increase driven by demand and premium products**
  - P248 · management_discussion: "primarily due to a 6% increase in capacity driven by continued strength in demand"
- **Optional: CrowdStrike outage reduced revenue**
  - P249 · management_discussion: "direct revenue impact of approximately $380 million"
- **Not extracted: Unit revenue stayed flat because revenue grew with capacity**: "Total revenue per available seat mile ("TRASM") remained flat as revenues increased at the same rate as capacity"

- [ ] Reviewed. Disagreements:

### `jnj-innovative-medicine-sales-drivers` · revenue_cost_driver

**Q:** What drove sales growth in Johnson & Johnson's Innovative Medicine segment in 2024?

Scope: [jnj-2024-12-29.htm](https://www.sec.gov/Archives/edgar/data/200406/000020040625000038/jnj-20241229.htm) · accession 0000200406-25-000038 · period ended 2024-12-29

- **Required: Segment sales up 4.0% (5.7% operational)**
  - P177 · management_discussion: "Innovative Medicine segment sales in 2024 were $57.0 billion, an increase of 4.0%"
- **Required: Growth drivers: oncology share gains and launches**
  - P184 · management_discussion: "Strong sales of DARZALEX (daratumumab) were driven by continued share gains"
  - P186 · management_discussion: "OPSUMIT (macitentan) and UPTRAVI (selexipag) was driven by market growth"
- **Required: Offsets: biosimilars and COVID-19 vaccine decline**
  - P179 · management_discussion: "share loss primarily due to European biosimilar entrants"
  - P182 · management_discussion: "decline in COVID-19 vaccine revenue"
  - P185 · management_discussion: "ZYTIGA (abiraterone acetate) due to loss of exclusivity"

- [ ] Reviewed. Disagreements:

### `lmt-aeronautics-sales-drivers` · revenue_cost_driver

**Q:** What caused the change in Lockheed Martin's Aeronautics net sales in 2024?

Scope: [lmt-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/936468/000093646825000009/lmt-20241231.htm) · accession 0000936468-25-000009 · period ended 2024-12-31

- **Required: Increase from F-35 and F-16 volume, partially offset**
  - P336 · management_discussion: "higher net sales of $1.0 billion on the F-35 program due to higher volume"

- [ ] Reviewed. Disagreements:

### `dal-labor-cost-drivers` · revenue_cost_driver

**Q:** What were the main drivers of the change in Delta's salaries, wages and benefits expense in 2024?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

- **Required: Higher wages drove employee costs (summary only)**
  - P250 · management_discussion: "higher employee-related costs from increased wages"
- **Not extracted: Specific drivers of salaries and related costs**: "base pay increases for eligible employees of 5% effective June 1, 2024"

Note: Only the MD&A overview sentence was extracted. The line-item explanation (5% base pay rise, pilot raises, $19 minimum wage, CrowdStrike crew costs) is in the dropped Results of Operations.

- [ ] Reviewed. Disagreements:

### `nke-direct-versus-wholesale-paraphrase` · terminology_paraphrase

**Q:** How much of the sneaker maker's revenue comes from selling straight to shoppers rather than through retailers it does not own?

Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

- **Required: NIKE Direct revenue and share of NIKE Brand revenues**
  - P295 · management_discussion: "represented approximately 42% of total NIKE Brand revenues for fiscal 2025"
  - P331 · management_discussion: "NIKE Direct revenues were $18.8 billion in fiscal 2025"
- **Optional: Wholesale revenue change**
  - P330 · management_discussion: "NIKE Brand wholesale revenues decreased 7% on a reported basis" (also matches P296)

Note: Wholesale dollar revenue appears only in revenue tables, which the parser does not extract.

- [ ] Reviewed. Disagreements:

### `lmt-backlog-paraphrase` · terminology_paraphrase

**Q:** How large is Lockheed Martin's pile of contracted work it has not yet delivered?

Scope: [lmt-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/936468/000093646825000009/lmt-20241231.htm) · accession 0000936468-25-000009 · period ended 2024-12-31

- **Required: Backlog $176.0 billion at year-end 2024**
  - P282 · management_discussion: "our backlog was $176.0 billion compared with $160.6 billion"
- **Optional: Backlog growth from F-35 orders**
  - P339 · management_discussion: "Backlog increased in 2024 compared to 2023 primarily due to higher orders on the F-35 program"

- [ ] Reviewed. Disagreements:

### `dal-unit-revenue-terminology` · terminology_paraphrase

**Q:** What does Delta mean by total revenue per available seat mile, and how did it change in 2024?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

- **Not extracted: Definition of TRASM**: "TRASM - Total Revenue per ASM. The amount of total revenue earned per ASM during a reporting period."
- **Not extracted: TRASM change in 2024**: "Total revenue per available seat mile ("TRASM") remained flat as revenues increased at the same rate as capacity"

Note: Answerable from the filing, but no evidence survives extraction. Report as an extraction-gap case, not as a retrieval miss or a negative.

- [ ] Reviewed. Disagreements:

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

- [ ] Reviewed. Disagreements:

### `nke-inventory-comparison` · multi_evidence

**Q:** Compare what Nike's fiscal 2024 and fiscal 2025 10-Ks say about inventory levels.

Scope: [nke-2024-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018724000044/nke-20240531.htm) · accession 0000320187-24-000044 · period ended 2024-05-31
Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

- **Required: FY2024 10-K: inventories $7.5 billion, down 11%**
  - P303 · management_discussion: "Inventories as of May 31, 2024 were $7.5 billion, a decrease of 11%"
  - P311 · management_discussion: "our inventory levels were healthy"
- **Required: FY2025 10-K: inventories $7.5 billion, flat**
  - P298 · management_discussion: "Inventories as of May 31, 2025 were $7.5 billion, flat compared to the prior year"

- [ ] Reviewed. Disagreements:

### `lmt-f35-share-and-risk` · multi_evidence

**Q:** What share of Lockheed Martin's sales comes from the F-35 program, and what risks does the company tie to that program?

Scope: [lmt-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/936468/000093646825000009/lmt-20241231.htm) · accession 0000936468-25-000009 · period ended 2024-12-31

- **Required: F-35 is 26% of consolidated net sales**
  - P10 · business: "generating 26% of our total consolidated net sales"
  - P85 · risk_factors: "represented 26% of our total consolidated net sales in 2024"
- **Required: Program risks**
  - P86 · risk_factors: "Challenges and risks associated with this program include supplier performance"
  - P85 · risk_factors: "cut spending on this program or reduce or delay planned orders"

- [ ] Reviewed. Disagreements:

### `jnj-medtech-acquisitions-effect` · multi_evidence

**Q:** Which MedTech acquisitions did Johnson & Johnson complete in 2024, and how did management say they affected MedTech sales?

Scope: [jnj-2024-12-29.htm](https://www.sec.gov/Archives/edgar/data/200406/000020040625000038/jnj-20241229.htm) · accession 0000200406-25-000038 · period ended 2024-12-29

- **Required: Shockwave acquisition and its effect on MedTech sales**
  - P191 · management_discussion: "a positive 1.5% primarily related to the Shockwave acquisition"
  - P197 · management_discussion: "includes sales from Shockwave Medical (Shockwave) acquired on May 31, 2024"
- **Required: V-Wave acquisition**
  - P229 · management_discussion: "from the V-Wave acquisition in 2024"
  - P211 · management_discussion: "from the V-Wave acquisition in the MedTech business"

Note: Management ties V-Wave to in-process R&D expense, not to sales. Acquisition dates for V-Wave are only in Note 18 (Item 8, out of scope).

- [ ] Reviewed. Disagreements:

### `dal-unsupported-seat-pitch` · insufficient_evidence

**Q:** What is the seat pitch of Delta One suites on Delta's Airbus A350 aircraft?

Scope: [dal-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/27904/000002790425000004/dal-20241231.htm) · accession 0000027904-25-000004 · period ended 2024-12-31

**Insufficient evidence.** The visible text of the FY2024 10-K never mentions seat pitch, legroom or cabin dimensions. 'A350' appears only in fleet tables, order commitments and XBRL tags, and 'Delta One' only as a product or lounge name. The FY2023 10-K also contains no such terms.

- [ ] Reviewed. Disagreements:

### `nke-unsupported-shoe-price` · insufficient_evidence

**Q:** What is the retail price of the Nike Pegasus 41 running shoe in Japan?

Scope: [nke-2025-05-31.htm](https://www.sec.gov/Archives/edgar/data/320187/000032018725000047/nke-20250531.htm) · accession 0000320187-25-000047 · period ended 2025-05-31

**Insufficient evidence.** Neither NIKE 10-K mentions the Pegasus line or any product's retail price in Japan. The only pricing language is the generic risk that Nike 'may need to reduce wholesale or suggested retail prices'.

- [ ] Reviewed. Disagreements:

### `lmt-unsupported-employee-award` · insufficient_evidence

**Q:** Which Lockheed Martin engineers received the company's internal innovation award in 2024?

Scope: [lmt-2024-12-31.htm](https://www.sec.gov/Archives/edgar/data/936468/000093646825000009/lmt-20241231.htm) · accession 0000936468-25-000009 · period ended 2024-12-31

**Insufficient evidence.** No internal awards or award recipients are named in either Lockheed Martin 10-K. 'Chairman' appears only in the executive officer biographies.

- [ ] Reviewed. Disagreements:
