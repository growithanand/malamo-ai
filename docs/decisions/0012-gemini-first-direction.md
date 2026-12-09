# ADR 0012 · Direction: a Gemini-first financial research application

Status: accepted direction, not yet implemented (recorded December 9, 2026). Current behaviour and defaults are unchanged.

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
- **Not yet decided.** Changing defaults, planners or fallbacks needs its own design and evaluation.
