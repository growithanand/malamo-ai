# Adaptive workflow evaluation materials

| File | Purpose |
| --- | --- |
| `smoke-suite.json` | Five paired smoke cases with recorded replies for both arms. Replies come from scripted policies, not a real model. Run with `malamo compare-workflows`. |
| `development-suite.json` | 25 draft cases for human review before freezing. Expected figures are recomputed by `tests/test_agent_eval.py`. |
| `example-traces/` | Exports of the four scripted demonstrations and the evidence-recovery control. Regenerate with `scripts/adaptive_demo_traces.py`. |

The suites above have not been run against a live model. `live-cases.json` holds the five cases of the first live run, and `live-results/` its reports and traces. See [the evaluation plan](../../../docs/evaluation-adaptive.md).
