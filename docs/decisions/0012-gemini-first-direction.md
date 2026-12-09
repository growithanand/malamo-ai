# ADR 0012 · Direction: a Gemini-first financial research application

Status: accepted direction (recorded December 9, 2026). First step implemented: live investigations require Gemini (see below).

## Direction

- **Product.** MALAMO is a Gemini-first financial research application, not primarily a RAG chatbot.
- **Gemini.** Gemini drives live research planning, tool selection, investigation decisions and synthesis.
- **Python.** Python handles deterministic calculations, tool execution, validation, state management and safety constraints.
- **Offline demonstration mode** is not a product requirement.
- **Fallbacks.** Silent rules-based research fallbacks should eventually be removed from user-facing workflows.
- **Engineering infrastructure stays.** Offline tests, frozen evaluation fixtures and reproducible experiments remain valuable.
- **When Gemini is unavailable,** the result is an explicit interruption or a supported partial report, with retry options. It is never a silent downgrade to rules.
- **Hybrid RAG** (ADR 0010) is an investigation capability, not the central product architecture.
- **Cloud deployment.** All future implementation decisions account for it.

## Implications for current work

- **Rules planning.** The rules planner (`rule_plan`) and the rules-based completion path stay as evaluation infrastructure. Relying on them in user-facing workflows is to be phased out.
- **Sufficiency.** The evidence-sufficiency label (ADR 0011) fits this direction as a Gemini judgement validated in Python. The finding that production synthesis already abstains on the five negatives also shows that the remaining risk lies in the paths that run without Gemini.
- **Live investigations (implemented).** A live investigation always requests Gemini. If Gemini is not configured, fails to plan, or returns a plan that Python validation rejects, the run stops with `interruption` set (stage `configuration` or `planning`) and no local plan is substituted. If synthesis fails or filing evidence is left unsummarized (for example after resuming a checkpoint), the collected evidence is kept, `interruption.stage` is `synthesis` and the status is partial. A Gemini abstention is not an interruption. Offline runs, benchmarks and experiments that pass `allow_gemini_with_fixtures` keep the rules fallback.
- **Recovery.** The CLI and web save tool results before synthesis and commit finalization separately. A synthesis retry uses the original checkpoint and SEC provenance. The execution state distinguishes a finished run with partial coverage from a synthesis interruption.
- **Adaptive research (Milestone 1).** Live investigations in the CLI and workspace now run the adaptive Gemini research agent described in [ADR 0013](0013-adaptive-research-agent.md). The fixed plan remains available with `--orchestration plan` for comparison.
- **Not yet decided.** Filing questions, Explore and other workflows keep their current fallbacks; changing them needs its own design and evaluation.
