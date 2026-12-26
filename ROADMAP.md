# MALAMO roadmap

## Current state

- Live investigations run as an adaptive Gemini agent with verified figures, cited management explanations and explicit partial answers. [ADR 0013](docs/decisions/0013-adaptive-research-agent.md) · [Live results](docs/evaluation-adaptive.md#results-december-9-2026)
- Filing searches use hybrid retrieval (H1) with a persistent embedding cache and a disclosed keyword fallback. [Hybrid filing search](docs/usage.md#hybrid-filing-search)
- The web workspace serves anonymous visitors in temporary, isolated guest sessions with app-wide rate limits, and can still run behind a shared password. [Guest sessions](docs/deployment.md#guest-sessions)
- MALAMO is deployed at <https://malamo.duckdns.org> on a single Compute Engine VM: Docker Compose and Caddy behind HTTPS, commit-tagged images in a private Artifact Registry, and a daily Gemini request limit. [Deployment](docs/deployment.md)
- Other agents can request an investigation over A2A from a local, token-protected server. It has been run live locally and is not deployed. [ADR 0014](docs/decisions/0014-a2a-server.md)
- A separate agent compares two companies by sending MALAMO one A2A task per company. It has been evaluated live on eight questions: every figure was correct, and most answers were partial because correct text was removed. The checks have been corrected offline. [Results](docs/decisions/0015-company-comparison-agent.md#live-results-december-26-2026)

## Next

| Work | Done when |
| --- | --- |
| Production hybrid-retrieval check (not yet verified) | The [smoke test](docs/deployment.md#smoke-test-after-deploy) is run on the live site, and a filing search in a live investigation reads hybrid search, with no keyword fallback. |
| Workspace polish | Manual testing of the main flows is complete and the interface reflects the live-only product. |
| Measure the corrected checks | New live answers show how many correct statements are still removed; the target is below 10%. |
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
