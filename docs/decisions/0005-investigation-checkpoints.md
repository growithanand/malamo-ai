# ADR 0005 · Investigation checkpoints

## Decision

Save one investigation per explicitly requested SQLite file. Record the validated plan, issuer, question, data mode, filing cutoff, and offline fixture location when applicable. Persist each result with its evidence, source timestamps, and checksums. Store model usage as part of the report when a Gemini plan was used. Credentials stay in the surrounding process environment.

Write the plan before running the first research tool. Run each subsequent step inside a SQLite transaction that checks the latest saved state and reserves the file for that step. An interruption rolls back the current step. The previous committed plan and results remain available. Creating a checkpoint requires a new path, and a second process receives a busy error while the file is being advanced.

## Consequences

A restart can resume after a saved plan and skips finished steps, including steps that returned limited or missing evidence. It opens the original offline snapshot or reads the SEC as needed to finish. If a shared SEC endpoint returns new content, both source versions remain in the final report. Resuming after a completed run returns the stored report.
