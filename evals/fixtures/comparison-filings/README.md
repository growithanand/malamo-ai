# Amazon facts for the company comparisons

`amzn_facts.json` is the file from `unseen-filings` with one concept added:
`PaymentsToAcquireProductiveAssets`, the tag Amazon uses for purchases of property
and equipment. The earlier snapshot kept only the concepts MALAMO read at that time.

The added values were not downloaded from Company Facts. They come from the tagged
cash flow statements in Amazon's recorded 10-Ks for 2023 and 2024, and
`tests/test_comparison_evaluation.py` checks them against those filings.
