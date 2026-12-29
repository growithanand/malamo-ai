# MALAMO roadmap

## Current state

- Live investigations run as an adaptive Gemini agent with verified figures, cited management explanations and explicit partial answers. [ADR 0013](docs/decisions/0013-adaptive-research-agent.md) · [Live results](docs/evaluation-adaptive.md#results-december-9-2026)
- Filing searches use hybrid retrieval (H1) with a persistent embedding cache and a disclosed keyword fallback. [Hybrid filing search](docs/usage.md#hybrid-filing-search)
- The web workspace serves anonymous visitors in temporary, isolated guest sessions with app-wide rate limits, and can still run behind a shared password. [Guest sessions](docs/deployment.md#guest-sessions)
- The workspace has a Compare page that runs the comparison agent, with four saved examples and its own daily limit. It is live at <https://malamo.duckdns.org>. One comparison was run through it locally with Gemini on December 29, 2026, for $0.11; it returned a partial answer. [ADR 0015](docs/decisions/0015-company-comparison-agent.md#compare-page)
- MALAMO is deployed at <https://malamo.duckdns.org> on a single Compute Engine VM: Docker Compose and Caddy behind HTTPS, commit-tagged images in a private Artifact Registry, and a daily Gemini request limit. [Deployment](docs/deployment.md)
- Other agents can request an investigation over A2A from a local, token-protected server. It has been run live locally. The live site does not offer it to other agents. [ADR 0014](docs/decisions/0014-a2a-server.md)
- A separate agent compares two companies by sending MALAMO one A2A task per company. In a live run of ten new questions, every figure was correct, 12 of 15 expected parts were answered, and 4 of 8 answerable questions were complete. [Results](docs/decisions/0015-company-comparison-agent.md#new-questions-december-27-2026)

## Next

| Work | Done when |
| --- | --- |
| Production hybrid-retrieval check (not yet verified) | The [smoke test](docs/deployment.md#smoke-test-after-deploy) is run on the live site, and a filing search in a live investigation reads hybrid search, with no keyword fallback. |
| Workspace polish | Manual testing of the main flows is complete and the interface reflects the live-only product. |
| Evidence recovery | A live run shows a second search recovering evidence the first one missed. |
| Measure H1 in the agent | Hybrid and keyword ranking are compared inside the agent on the same reviewed questions, under a frozen protocol and an approved budget. |

## Later

- **Wider access.** Per-user accounts, persistent rate limits and quotas, a bounded worker queue and backups, if traffic outgrows guest sessions on one instance.
- **Indexed filings.** Pre-embed a published issuer set so a warm run makes no document embedding requests.
- **Broader research.** Compare two companies, follow disclosures into tables and notes, and handle historical issuer identities, once benchmark cases establish the need.

## Evaluation rules

- Deterministic financial, scope, citation and recovery checks are release gates.
- Live evaluations need a frozen protocol and an approved budget. The fixed-plan workflow remains the comparator. [Adaptive evaluation plan](docs/evaluation-adaptive.md)
- The independent retrieval holdout is used only with separate approval.
