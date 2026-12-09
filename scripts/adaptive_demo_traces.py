"""Replay the scripted adaptive demonstrations and write their traces.

The policies live in tests/agent_demos.py. They are scripted tests of
orchestration and validation over frozen development fixtures; no Gemini or
SEC network call is made.

    uv run --locked --offline --extra gemini python scripts/adaptive_demo_traces.py
"""

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from agent_demos import DEMOS, run_demo  # noqa: E402

from malamo.agent_store import RunStore  # noqa: E402

NOTE = (
    "Scripted policy (tests/agent_demos.py) over frozen development fixtures. "
    "It tests orchestration and validation; real Gemini tool choice, answer "
    "quality, latency and cost are not measured. Token counts come from the mock."
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "evals" / "proposed" / "adaptive" / "example-traces",
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch:
        store = RunStore(Path(scratch) / "runs.sqlite")
        for index, name in enumerate(DEMOS, 1):
            report, _, _, exported = run_demo(name, store, run_id=f"{index:x}" * 64)
            data = json.loads(exported.model_dump_json())
            data["note"] = f"{NOTE} {DEMOS[name].note}"
            path = args.output / f"{name}.json"
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            print(
                f"{name}: {exported.status}, {exported.execution_status}, "
                f"{exported.stop_reason}; {exported.usage.tool_invocations} tools, "
                f"{exported.usage.generation_attempts} attempts -> {path.name}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
