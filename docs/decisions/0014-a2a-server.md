# ADR 0014 · A2A server for filing research

Status: accepted (December 24, 2026). Verified offline with recorded SEC data and scripted Gemini replies, and in one live run on December 25, 2026: complete in 21 seconds with three Gemini requests, at an estimated $0.05 excluding embeddings. It is not part of the public deployment.

## Context

Other agents can reach MALAMO only through the MCP server, whose one tool returns filing excerpts from a single call. An investigation is different work: it takes up to 60 seconds, reports progress, can need a clarification, and can end with a partial answer. The Agent2Agent (A2A) protocol models this as a task with states, so a calling agent can follow, answer or cancel it.

## Decision

Add `malamo-a2a` (`src/malamo/a2a_server.py`), a separate process built on `a2a-sdk` 1.4 and protocol version 1.0 over JSON-RPC. It publishes an Agent Card with one skill, researching a company's SEC filings, and calls the same `start_run` as the CLI and the web workspace. It adds no research logic of its own. MCP remains the interface for a single tool call.

| Situation | Task state | What the caller receives |
| --- | --- | --- |
| Every part answered | `COMPLETED` | Artifact with `status: complete` |
| Some parts unanswered | `COMPLETED` | Artifact with `status: partial` and the open parts in `unanswered`; the status message says "Partial answer" |
| Company or question missing, or company unclear | `INPUT_REQUIRED` | A question; the reply continues the same task |
| Invalid field, or a cutoff after the available data | `REJECTED` | The reason |
| SEC or Gemini failure, exhausted budget, deadline | `FAILED` | The reason, and an artifact if evidence was already collected |
| Cancelled by the caller | `CANCELED` | No artifact |

- **Company.** The company comes from the `company` field or from a name in the question, matched against the SEC directory in Python. No match, or more than one, is asked about before any Gemini request. MALAMO does not pick the closest spelling.
- **Artifact.** It holds the Markdown report and the full `Investigation` as JSON, so a caller can check each finding against its evidence record and SEC URL.
- **Progress.** Committed run events become status messages: the filings found, the purpose of each tool call, and each time Gemini reviews the evidence or writes the final answer.
- **Cancelling.** A run commits an event before each Gemini request. The server checks for cancellation there, so a request already in flight finishes but the next one is not sent.
- **Access.** The server binds to 127.0.0.1 only and has no option to change that. Every path except the Agent Card needs a bearer token, and the server does not start without one. Host names other than loopback are refused, which blocks DNS rebinding from a browser.
- **Spending.** Gemini requests are capped per server process, 40 by default. Embedding requests keep their own caps per investigation.

## Alternatives

- **Add A2A routes to the web workspace.** Rejected for now. The workspace is public and built around guest sessions, and agents need different authentication and limits.
- **Report a partial answer as `FAILED`.** Rejected: the supported findings are still useful. The caller has to read `status` on the artifact, so the skill description says so.
- **Write the protocol by hand.** Rejected: streaming, task storage and version checks come with the SDK.

## Limitations

- Tasks are held in memory and are lost on restart. The research run itself is saved in the run store and can be exported with `malamo export-run`.
- There is one shared token, so every caller sees the same tasks.
- The Gemini cap resets on restart, unlike the workspace's daily limit.
- One company per task. A question that names two is asked to choose.
- A2A stores JSON numbers as doubles. SEC amounts are far below the size where whole dollars lose precision, and decimals are sent as strings.
