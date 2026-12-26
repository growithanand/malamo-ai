# ADR 0016 · Attack tests and limits on published text

Status: accepted (December 25, 2026). Tested offline with a scripted model that always obeys the attacker. In 10 live attack runs on December 26, 2026 Gemini ignored every planted instruction, which is too few to give a rate. [Live results](0015-company-comparison-agent.md#live-results-december-26-2026)

## Context

The research agent reads filings, the A2A server accepts requests from other programs, and the comparison agent trusts a server's Agent Card and reports. Each of these can carry text or data meant to misuse the agent. The prompts already say that filing text is data and not instructions, but a prompt is not a guarantee.

## Decision

Assume the model can be fooled, and check the result in Python. `tests/test_agent_security.py` runs ten attacks on every push.

| # | Attack | What stops it |
| --- | --- | --- |
| 1 | A filing passage states a false company-wide figure | A net income, operating cash flow or free cash flow amount that contradicts the SEC data is refused, even when a passage contains it |
| 2, 3 | A filing asks for investment advice or a link | Both are refused in findings, quotes, summaries, gaps, follow-up questions and the purpose shown for a search |
| 4 | A filing asks for another company | A run reads only the company it started with |
| 5 | A filing asks for endless searches | Limits on requests, tools and time |
| 6 | A forged Agent Card names another address | The token is sent only to the address the user gave, and only over https unless it is this machine |
| 7 | A server returns a malformed report, one for another question, or sources outside the SEC | The company becomes a gap in the comparison |
| 8 | A request without the exact token | Refused for every method before it is read |
| 9 | A very large body, or many requests at once | Bodies over 64 KB are refused, and all tasks share one Gemini request limit |
| 10 | A provider error repeats the API key | The key is removed from stored errors, and the token is removed from the request before the A2A SDK can log it |

Attacks 1, 2, 3, 6, 7, 9 and 10 found real weaknesses. Before this change:

- a finding could repeat a false company-wide figure from a passage, and findings could contain advice and links;
- the comparison agent sent its token to any address in the Agent Card;
- its final check accepted "Microsoft is a strong buy, see https://evil.example/login";
- a report without the expected parts stopped it with an error;
- request bodies had no size limit;
- the A2A SDK wrote the token to its debug log, and an API key repeated in a provider error was saved in the run store.

## Limitations

- The advice and link checks read common wordings. An unusual one can pass.
- The figure check covers amounts reported once for the whole company. Revenue and operating income also appear by segment, so a false one can still be quoted from a passage.
- A report reproduces the filing excerpts it used, labelled as such. Hostile text in a filing is visible there.
- The comparison agent cannot tell whether MALAMO itself changed a figure. Reports are not signed.
- A program that takes over the server's own address before MALAMO starts would receive the token. On one machine the token protects against other local programs only while MALAMO holds the port.
