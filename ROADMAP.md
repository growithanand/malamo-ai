# MALAMO roadmap

## Current state

- Live investigations run as an adaptive Gemini agent with verified figures, cited management explanations and explicit partial answers. [ADR 0013](docs/decisions/0013-adaptive-research-agent.md) · [Live results](docs/evaluation-adaptive.md#results-december-9-2026)
- Filing searches use hybrid retrieval (H1) with a persistent embedding cache and a disclosed keyword fallback. [Hybrid filing search](docs/usage.md#hybrid-filing-search)
- The web workspace is ready for a single-instance deployment behind a shared password. [Deployment](docs/deployment.md)

## Next

| Work | Done when |
| --- | --- |
| Deploy | The hosted workspace passes the post-deploy smoke test, including a filing search that runs hybrid retrieval without fallback. |
| Workspace polish | Manual testing of the main flows is complete and the interface reflects the live-only product. |
| Evidence recovery | A live run shows a second search recovering evidence the first one missed. |
| Measure H1 in the agent | Hybrid and keyword ranking are compared inside the agent on the same reviewed questions, under a frozen protocol and an approved budget. |

## Later

- **Wider access.** Per-user accounts, a persistent quota ledger, a bounded worker queue and backups, if the workspace is opened beyond a shared password.
- **Indexed filings.** Pre-embed a published issuer set so a warm run makes no document embedding requests.
- **Broader research.** Compare two companies, follow disclosures into tables and notes, and handle historical issuer identities, once benchmark cases establish the need.

## Evaluation rules

- Deterministic financial, scope, citation and recovery checks are release gates.
- Live evaluations need a frozen protocol and an approved budget. The fixed-plan workflow remains the comparator. [Adaptive evaluation plan](docs/evaluation-adaptive.md)
- The independent retrieval holdout is used only with separate approval.
