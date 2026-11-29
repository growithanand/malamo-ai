# ADR 0002 · Filing questions

## Context

A financial brief answers a fixed set of numeric questions. For a focused question about business, risks, or management commentary, the source is usually narrative text that needs to be located in the filing.

## Decision

- Resolve an exact ticker or an unambiguous company name using the SEC ticker index. Use Submissions to select the latest eligible original 10-K by its fiscal year end, subject to the filing cutoff.
- Search narrative text from Items 1, 1A, and 7. Recognize section boundaries in the filing body, skip hidden markup and tables, and link excerpts to the corresponding section anchor when present.
- Keep lexical retrieval as the offline baseline. Rank by question overlap and term rarity, with section preferences for broad business and risk questions. Return up to four excerpts from one filing. A partial result records when the available passages are a poor match.
- Offer one opt-in Gemini synthesis call with a 12-second request timeout, 1,024 output tokens, low thinking, and Interaction storage disabled. No tools are passed to Gemini. Each claim must reference a selected passage and include a continuous quote. Numeric expressions must appear in that quote. A rejected answer leaves the selected excerpts available. [Gemini Interactions API](https://aistudio.google.com/docs/interactions-overview) · [Structured output](https://aistudio.google.com/docs/structured-output)

## Consequences

Lexical matching is cheap, reproducible, and can miss related ideas with different wording. The HTML extractor relies on recognizable section headings. The report links to one annual filing, so questions about interim updates or multiple companies may need more sources. A matching quote verifies the quotation and its provenance. It cannot establish that a paraphrased claim follows from the quote, which will need human-reviewed evaluation before expanding synthesis.
