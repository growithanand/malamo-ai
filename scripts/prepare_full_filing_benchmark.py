import argparse
import hashlib
from pathlib import Path

from malamo.sec import ARCHIVES_ROOT, FixtureManifest, SecError, open_source

ROOT = Path(__file__).resolve().parents[1]
PINNED = ROOT / "evals" / "fixtures" / "full-filings"


def _matches(path: Path, checksum: str) -> bool:
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == checksum


def prepare(output: Path) -> int:
    manifest_bytes = (PINNED / "manifest.json").read_bytes()
    manifest = FixtureManifest.model_validate_json(manifest_bytes)
    output.mkdir(parents=True, exist_ok=True)
    pending = []
    for url, record in manifest.documents.items():
        if Path(record.file).name != record.file:
            raise SecError(
                f"Invalid source filename in benchmark manifest. {record.file}"
            )
        local = output / record.file
        if _matches(local, record.sha256):
            continue
        bundled = PINNED / record.file
        if bundled.is_file():
            if not _matches(bundled, record.sha256):
                raise SecError(f"Bundled benchmark source checksum mismatch. {bundled}")
            local.write_bytes(bundled.read_bytes())
        elif url.startswith(ARCHIVES_ROOT + "/"):
            pending.append((url, record, local))
        else:
            raise SecError(f"Missing bundled benchmark source. {bundled}")
    if pending:
        with open_source("live", None) as source:
            for url, record, local in pending:
                document = source.get_raw(url)
                if document.source.sha256 != record.sha256:
                    raise SecError(
                        f"The SEC response differs from the frozen benchmark. {url}"
                    )
                local.write_bytes(document.content)
    (output / "manifest.json").write_bytes(manifest_bytes)
    return len(pending)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Prepare the frozen full filing benchmark."
    )
    parser.add_argument(
        "--output", type=Path, default=ROOT / "reports" / "full-filings"
    )
    args = parser.parse_args()
    try:
        fetched = prepare(args.output)
    except (OSError, ValueError, SecError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Prepared {args.output} with {fetched} SEC downloads.")


if __name__ == "__main__":
    main()
