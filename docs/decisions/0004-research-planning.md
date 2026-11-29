# ADR 0004 · Bounded research planning

## Decision

Resolve the issuer against the SEC before planning. A plan contains one or two distinct steps from `research`, `ask`, and `compare`. Each step retains its question and returns the same evidence the corresponding CLI command would return. The runner shares successful SEC reads across steps and keeps the company and filing cutoff fixed.

The default planner uses local rules. The optional Gemini planner makes one structured request, with a 512-token output limit and a 12-second request timeout. Reject unknown, duplicate, or excess tools. Use the local plan if the model request fails or a mixed financial question loses either the figures or the commentary. Tool execution and financial calculations run in Python.

## Consequences

The report shows which steps ran, their sources, and the model usage when available. For questions about causes, the report checks for attribution language in excerpts about each named metric. It flags partial coverage when the excerpts do not explain all the requested changes. This workflow establishes a baseline for evaluating replanning and recovery.
