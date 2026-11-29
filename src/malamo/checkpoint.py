import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import ValidationError

from malamo.evidence import InvestigationProgress

_SCHEMA = """
CREATE TABLE checkpoint (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    progress TEXT NOT NULL
)
"""


class CheckpointError(Exception):
    """A checkpoint problem that can be reported by the CLI."""


def _checkpoint_error(exc: sqlite3.Error) -> CheckpointError:
    if getattr(exc, "sqlite_errorcode", None) in {
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    }:
        return CheckpointError(
            "This checkpoint is in use. Resume it after the other run ends."
        )
    return CheckpointError("Cannot read or write the MALAMO checkpoint.")


class Checkpoint:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @classmethod
    def create(cls, path: Path) -> "Checkpoint":
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb"):
                pass
        except FileExistsError as exc:
            raise CheckpointError(
                "The checkpoint already exists. Use malamo resume or choose a new path."
            ) from exc
        except OSError as exc:
            raise CheckpointError(f"Cannot create checkpoint at {path}.") from exc

        checkpoint = cls.open(path)
        try:
            checkpoint._connection.execute(_SCHEMA)
        except sqlite3.Error as exc:
            checkpoint._connection.close()
            raise _checkpoint_error(exc) from exc
        return checkpoint

    @classmethod
    def open(cls, path: Path) -> "Checkpoint":
        try:
            path = path.resolve(strict=True)
            connection = sqlite3.connect(
                f"{path.as_uri()}?mode=rw",
                uri=True,
                isolation_level=None,
                timeout=0,
            )
        except (OSError, sqlite3.Error) as exc:
            raise CheckpointError(f"Cannot open checkpoint at {path}.") from exc
        return cls(connection)

    def __enter__(self) -> "Checkpoint":
        return self

    def __exit__(self, *_exc: object) -> None:
        self._connection.close()

    def initialize(self, progress: InvestigationProgress) -> None:
        try:
            self._connection.execute(
                "INSERT INTO checkpoint (id, progress) VALUES (1, ?)",
                (progress.model_dump_json(),),
            )
        except sqlite3.Error as exc:
            raise _checkpoint_error(exc) from exc

    def read(self) -> InvestigationProgress:
        try:
            row = self._connection.execute(
                "SELECT progress FROM checkpoint WHERE id = 1"
            ).fetchone()
        except sqlite3.Error as exc:
            raise _checkpoint_error(exc) from exc
        if row is None:
            raise CheckpointError("The investigation stopped before it saved a plan.")
        try:
            return InvestigationProgress.model_validate_json(row[0])
        except ValidationError as exc:
            raise CheckpointError(
                "The checkpoint data is invalid or from an unsupported version."
            ) from exc

    @contextmanager
    def edit(self) -> Iterator[InvestigationProgress]:
        """Hold a write lock for one step so only one resume can advance it."""
        try:
            self._connection.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as exc:
            raise _checkpoint_error(exc) from exc
        try:
            progress = self.read()
            yield progress
            self._connection.execute(
                "UPDATE checkpoint SET progress = ? WHERE id = 1",
                (progress.model_dump_json(),),
            )
            self._connection.commit()
        except sqlite3.Error as exc:
            self._connection.rollback()
            raise _checkpoint_error(exc) from exc
        except BaseException:
            self._connection.rollback()
            raise
