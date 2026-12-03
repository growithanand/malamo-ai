import argparse
import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile

from malamo.sec import FixtureSecSource, SecError

ROOT = Path(__file__).resolve().parents[1]
PINNED = ROOT / "evals" / "fixtures" / "full-filings"


def _matches(path: Path, checksum: str) -> bool:
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == checksum


def _write_atomic(path: Path, content: bytes) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def prepare(output: Path) -> int:
    source = FixtureSecSource(PINNED)
    output.mkdir(parents=True, exist_ok=True)
    copied = 0
    for url, record in source.manifest.documents.items():
        if Path(record.file).name != record.file:
            raise SecError(
                f"Invalid source filename in benchmark manifest. {record.file}"
            )
        local = output / record.file
        if _matches(local, record.sha256):
            continue
        _write_atomic(local, source.get_raw(url).content)
        copied += 1
    _write_atomic(output / "manifest.json", (PINNED / "manifest.json").read_bytes())
    return copied


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Prepare the frozen full filing benchmark."
    )
    parser.add_argument(
        "--output", type=Path, default=ROOT / "reports" / "full-filings"
    )
    args = parser.parse_args()
    try:
        copied = prepare(args.output)
    except (OSError, ValueError, SecError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Prepared {args.output} from the bundled snapshot. {copied} files copied.")


if __name__ == "__main__":
    main()
