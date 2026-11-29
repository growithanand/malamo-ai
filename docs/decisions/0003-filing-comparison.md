# ADR 0003 · Filing comparison

## Decision

Select the two most recent original 10-Ks with distinct fiscal year ends that were filed by the cutoff. Rank excerpts separately for each filing, using the same question and section scope. Within the same section, pair identical wording first, then pair closely matching statements by word order and overlap. Each pair holds the original text and identifies a passage in each filing.

The comparison runs in Python. A normal live run makes four reads from the SEC for ticker resolution, filing history, and two annual reports. If one filing is unavailable or yields no relevant evidence, the report preserves the other filing's excerpts and marks the result as partial when possible.

## Consequences

The result provides a reproducible baseline for evaluating future changes to retrieval. Text similarity is sensitive to phrasing and the selection of excerpts. A match can highlight a change in wording or a reported figure. A missing match leaves the underlying change unclear. The report retains the selected passages so the reader can examine additional context.
