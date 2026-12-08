"""Write every extracted passage of each frozen 10-K for annotation.

Annotators read these files instead of search results, so no retriever decides
which passages they see. Each line carries the section, the anchor that an
evidence annotation must reference, and the passage text, in document order.

Example:
  uv run --locked --offline python scripts/dump_filing_passages.py \
      evals/fixtures/independent-retrieval-filings --output reports/annotation
"""

import argparse
from pathlib import Path

from malamo.filings import extract_passages
from malamo.sec import FixtureSecSource, SecError


def dump(fixtures: Path, output: Path) -> list[Path]:
    source = FixtureSecSource(fixtures)
    output.mkdir(parents=True, exist_ok=True)
    written = []
    for url, record in sorted(source.manifest.documents.items()):
        if not record.file.endswith(".htm"):
            continue
        passages = extract_passages(source.get_raw(url))
        target = output / f"{Path(record.file).stem}.passages.md"
        lines = [f"# {record.file}", "", f"Source: {url}", f"SHA-256: {record.sha256}"]
        for passage in passages:
            anchor = passage.url.split("#", 1)[1] if "#" in passage.url else ""
            lines += [
                "",
                f"## {passage.id} · {passage.section} · #{anchor}",
                passage.text,
            ]
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        written = dump(args.fixtures, args.output)
    except SecError as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Wrote {len(written)} passage files to {args.output}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
