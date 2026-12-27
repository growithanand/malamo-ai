"""Durable state for adaptive research runs.

One SQLite database holds many runs. Every state change is a short
transaction, so evidence is committed before a later model decision can use
it, and a crash loses at most the call that was in flight. A run is advanced
only by the holder of its lease; a concurrent resume gets RunBusy instead of
repeating an action. The store has no HTTP dependency, so the same file can
later sit on a durable volume behind a hosted worker.
"""

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from malamo.evidence import EvidenceRecord, Investigation

STORE_VERSION = 1
LEASE_SECONDS = 120.0
# How long a write waits while other runs write to the same file.
LOCK_TIMEOUT_SECONDS = 30.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS store_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    phase TEXT NOT NULL,
    state TEXT NOT NULL,
    report TEXT,
    lease_owner TEXT,
    lease_expires REAL
);
CREATE TABLE IF NOT EXISTS events (
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    at TEXT NOT NULL,
    type TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS evidence (
    run_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    record TEXT NOT NULL,
    PRIMARY KEY (run_id, evidence_id)
);
CREATE TABLE IF NOT EXISTS actions (
    run_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    step INTEGER NOT NULL,
    action_key TEXT NOT NULL,
    status TEXT NOT NULL,
    record TEXT NOT NULL,
    result TEXT,
    PRIMARY KEY (run_id, action_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS committed_action_key
    ON actions (run_id, action_key) WHERE status = 'committed';
CREATE TABLE IF NOT EXISTS attempts (
    run_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    purpose TEXT NOT NULL,
    status TEXT NOT NULL,
    reserved_at TEXT NOT NULL,
    finished_at TEXT,
    estimated_input_tokens INTEGER NOT NULL,
    usage TEXT,
    error TEXT,
    PRIMARY KEY (run_id, attempt)
);
CREATE TABLE IF NOT EXISTS dispatches (
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    parent INTEGER,
    status TEXT NOT NULL,
    reserved_at TEXT NOT NULL,
    settled_at TEXT,
    detail TEXT,
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS issuer_directories (
    sha256 TEXT PRIMARY KEY,
    entries TEXT NOT NULL
);
"""


class RunStoreError(Exception):
    """A run store problem that can be shown to the user."""


class RunBusy(RunStoreError):
    """Another process holds the run's lease."""


class LeaseLost(RunStoreError):
    """This process no longer owns the run, so its result must be discarded."""


class RunNotFound(RunStoreError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Attempt(BaseModel):
    attempt: int
    purpose: str
    status: str
    estimated_input_tokens: int
    usage: dict[str, Any] | None = None
    error: str | None = None


class StoredAction(BaseModel):
    action_id: str
    step: int
    action_key: str
    status: str
    record: dict[str, Any]
    result: dict[str, Any] | None = None


class Dispatch(BaseModel):
    """One entry of the SEC dispatch ledger.

    ``sec_read`` is a logical document read (one budget slot); ``sec_request``
    is one physical HTTP attempt for it, retries included. A row is written
    and committed before the request is admitted, so a crash leaves it as
    evidence that the attempt may have been sent. Statuses: ``reserved``
    (outcome not yet recorded), ``suppressed`` (refused at admission, known
    not sent), ``observed`` (a response or transport error was recorded),
    ``read``/``failed`` (a logical read's outcome), and ``uncertain`` (a
    reserved row found unsettled on recovery).
    """

    seq: int
    kind: str
    target: str
    parent: int | None = None
    status: str
    detail: str | None = None


class Event(BaseModel):
    seq: int
    at: str
    type: str
    data: dict[str, Any]


@dataclass
class RunSnapshot:
    """Every table of one run read inside a single read transaction.

    Its methods mirror RunStore's reads, so report and export code can take
    either; the snapshot never mixes rows from before and after a commit.
    """

    run_id: str
    phase: str
    saved_state: dict[str, Any]
    saved_report: Investigation | None
    records: dict[str, EvidenceRecord]
    stored_actions: list[StoredAction]
    stored_attempts: list[Attempt]
    stored_events: list[Event]
    stored_dispatches: list[Dispatch] = field(default_factory=list)
    directory_entries: list[list[Any]] | None = None

    def state(self, run_id: str) -> dict[str, Any]:
        return self.saved_state

    def report(self, run_id: str) -> Investigation | None:
        return self.saved_report

    def evidence(self, run_id: str) -> dict[str, EvidenceRecord]:
        return dict(self.records)

    def actions(self, run_id: str) -> list[StoredAction]:
        return list(self.stored_actions)

    def attempts(self, run_id: str) -> list[Attempt]:
        return list(self.stored_attempts)

    def events(self, run_id: str, after: int = 0) -> list[Event]:
        return [event for event in self.stored_events if event.seq > after]

    def dispatches(self, run_id: str, kind: str | None = None) -> list[Dispatch]:
        return [d for d in self.stored_dispatches if kind in (None, d.kind)]

    def directory(self, sha256: str | None) -> list[list[Any]] | None:
        return self.directory_entries if sha256 else None


class RunStore:
    def __init__(self, path: Path, *, clock=time.time) -> None:
        self.path = path
        self.clock = clock
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as connection:
                connection.executescript(_SCHEMA)
                connection.execute(
                    "INSERT OR IGNORE INTO store_meta VALUES ('version', ?)",
                    (str(STORE_VERSION),),
                )
                (version,) = connection.execute(
                    "SELECT value FROM store_meta WHERE key = 'version'"
                ).fetchone()
        except (OSError, sqlite3.Error) as exc:
            raise RunStoreError(f"Cannot open the run store at {path}.") from exc
        if int(version) != STORE_VERSION:
            raise RunStoreError("The run store is from an unsupported version.")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            self.path, timeout=LOCK_TIMEOUT_SECONDS, isolation_level=None
        )
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connect() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.execute("COMMIT")
            except sqlite3.Error as exc:
                # A locked store refuses BEGIN, and then nothing has to be undone.
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise RunStoreError("Cannot update the run store.") from exc
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    # Runs and leases

    def create(self, run_id: str, state: dict[str, Any], owner: str) -> None:
        now = _now()
        with self._transaction() as tx:
            tx.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?, NULL, ?, ?)",
                (
                    run_id,
                    now,
                    now,
                    state["phase"],
                    json.dumps(state),
                    owner,
                    self.clock() + LEASE_SECONDS,
                ),
            )

    def delete(self, run_id: str) -> None:
        """Remove a run and everything recorded for it.

        A run still executing loses its row, so its next write fails and it
        stops without recreating anything.
        """
        with self._transaction() as tx:
            for table in ("events", "evidence", "actions", "attempts", "dispatches"):
                tx.execute(f"DELETE FROM {table} WHERE run_id = ?", (run_id,))
            tx.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))

    def exists(self, run_id: str) -> bool:
        with self._connect() as connection:
            return bool(
                connection.execute(
                    "SELECT 1 FROM runs WHERE run_id = ?", (run_id,)
                ).fetchone()
            )

    def acquire(self, run_id: str, owner: str) -> None:
        """Take the lease, or raise RunBusy if another live owner holds it."""
        with self._transaction() as tx:
            row = tx.execute(
                "SELECT lease_owner, lease_expires FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                raise RunNotFound("The research run is unavailable.")
            holder, expires = row
            if holder not in (None, owner) and expires and expires > self.clock():
                raise RunBusy("This research run is already in progress.")
            tx.execute(
                "UPDATE runs SET lease_owner = ?, lease_expires = ? WHERE run_id = ?",
                (owner, self.clock() + LEASE_SECONDS, run_id),
            )

    def release(self, run_id: str, owner: str) -> None:
        with self._transaction() as tx:
            tx.execute(
                "UPDATE runs SET lease_owner = NULL, lease_expires = NULL "
                "WHERE run_id = ? AND lease_owner = ?",
                (run_id, owner),
            )

    @contextmanager
    def edit(self, run_id: str, owner: str) -> Iterator["RunTransaction"]:
        """One short transaction; fails with LeaseLost if the lease moved on."""
        with self._transaction() as tx:
            row = tx.execute(
                "SELECT state, lease_owner FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                raise RunNotFound("The research run is unavailable.")
            if row[1] != owner:
                raise LeaseLost("Another process took over this research run.")
            transaction = RunTransaction(tx, run_id, json.loads(row[0]))
            yield transaction
            state = transaction.state
            tx.execute(
                "UPDATE runs SET state = ?, phase = ?, updated_at = ?, "
                "lease_expires = ?, report = COALESCE(?, report) WHERE run_id = ?",
                (
                    json.dumps(state),
                    state["phase"],
                    _now(),
                    self.clock() + LEASE_SECONDS,
                    transaction.report,
                    run_id,
                ),
            )

    # Reads (no lease needed)

    def snapshot(self, run_id: str) -> RunSnapshot:
        """Read the run, its evidence, actions, attempts and events at once."""
        with self._connect() as connection:
            connection.execute("BEGIN")
            try:
                row = connection.execute(
                    "SELECT phase, state, report FROM runs WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
                if row is None:
                    raise RunNotFound("The research run is unavailable.")
                snapshot = RunSnapshot(
                    run_id=run_id,
                    phase=row[0],
                    saved_state=json.loads(row[1]),
                    saved_report=Investigation.model_validate_json(row[2])
                    if row[2]
                    else None,
                    records=self._evidence(connection, run_id),
                    stored_actions=self._actions(connection, run_id),
                    stored_attempts=self._attempts(connection, run_id),
                    stored_events=self._events(connection, run_id, 0),
                    stored_dispatches=self._dispatches(connection, run_id),
                    directory_entries=self._directory(
                        connection,
                        (
                            (json.loads(row[1]).get("scope") or {}).get(
                                "directory_sha256"
                            )
                        ),
                    ),
                )
            finally:
                connection.execute("COMMIT")
        return snapshot

    def state(self, run_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT state FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        if row is None:
            raise RunNotFound("The research run is unavailable.")
        return json.loads(row[0])

    def report(self, run_id: str) -> Investigation | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT report FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        if row is None:
            raise RunNotFound("The research run is unavailable.")
        return Investigation.model_validate_json(row[0]) if row[0] else None

    def evidence(self, run_id: str) -> dict[str, EvidenceRecord]:
        with self._connect() as connection:
            return self._evidence(connection, run_id)

    def actions(self, run_id: str) -> list[StoredAction]:
        with self._connect() as connection:
            return self._actions(connection, run_id)

    def attempts(self, run_id: str) -> list[Attempt]:
        with self._connect() as connection:
            return self._attempts(connection, run_id)

    def events(self, run_id: str, after: int = 0) -> list[Event]:
        with self._connect() as connection:
            return self._events(connection, run_id, after)

    def dispatches(self, run_id: str, kind: str | None = None) -> list[Dispatch]:
        with self._connect() as connection:
            rows = self._dispatches(connection, run_id)
        return [d for d in rows if kind in (None, d.kind)]

    def save_directory(self, sha256: str, entries: list[list[Any]]) -> None:
        """Keep an SEC issuer directory, shared by every run that read it."""
        with self._transaction() as tx:
            tx.execute(
                "INSERT OR IGNORE INTO issuer_directories VALUES (?, ?)",
                (sha256, json.dumps(entries)),
            )

    def directory(self, sha256: str | None) -> list[list[Any]] | None:
        with self._connect() as connection:
            return self._directory(connection, sha256)

    @staticmethod
    def _directory(
        connection: sqlite3.Connection, sha256: str | None
    ) -> list[list[Any]] | None:
        if not sha256:
            return None
        row = connection.execute(
            "SELECT entries FROM issuer_directories WHERE sha256 = ?", (sha256,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def _dispatches(connection: sqlite3.Connection, run_id: str) -> list[Dispatch]:
        rows = connection.execute(
            "SELECT seq, kind, target, parent, status, detail FROM dispatches "
            "WHERE run_id = ? ORDER BY seq",
            (run_id,),
        ).fetchall()
        return [
            Dispatch(
                seq=row[0],
                kind=row[1],
                target=row[2],
                parent=row[3],
                status=row[4],
                detail=row[5],
            )
            for row in rows
        ]

    @staticmethod
    def _evidence(
        connection: sqlite3.Connection, run_id: str
    ) -> dict[str, EvidenceRecord]:
        rows = connection.execute(
            "SELECT record FROM evidence WHERE run_id = ? ORDER BY rowid",
            (run_id,),
        ).fetchall()
        records = (EvidenceRecord.model_validate_json(row[0]) for row in rows)
        return {record.id: record for record in records}

    @staticmethod
    def _actions(connection: sqlite3.Connection, run_id: str) -> list[StoredAction]:
        rows = connection.execute(
            "SELECT action_id, step, action_key, status, record, result "
            "FROM actions WHERE run_id = ? ORDER BY rowid",
            (run_id,),
        ).fetchall()
        return [
            StoredAction(
                action_id=row[0],
                step=row[1],
                action_key=row[2],
                status=row[3],
                record=json.loads(row[4]),
                result=json.loads(row[5]) if row[5] else None,
            )
            for row in rows
        ]

    @staticmethod
    def _attempts(connection: sqlite3.Connection, run_id: str) -> list[Attempt]:
        rows = connection.execute(
            "SELECT attempt, purpose, status, estimated_input_tokens, usage, "
            "error FROM attempts WHERE run_id = ? ORDER BY attempt",
            (run_id,),
        ).fetchall()
        return [
            Attempt(
                attempt=row[0],
                purpose=row[1],
                status=row[2],
                estimated_input_tokens=row[3],
                usage=json.loads(row[4]) if row[4] else None,
                error=row[5],
            )
            for row in rows
        ]

    @staticmethod
    def _events(connection: sqlite3.Connection, run_id: str, after: int) -> list[Event]:
        rows = connection.execute(
            "SELECT seq, at, type, data FROM events WHERE run_id = ? AND seq > ? "
            "ORDER BY seq",
            (run_id, after),
        ).fetchall()
        return [
            Event(seq=row[0], at=row[1], type=row[2], data=json.loads(row[3]))
            for row in rows
        ]


class RunTransaction:
    """Writes made while the run's lease is verified inside one transaction."""

    def __init__(
        self, tx: sqlite3.Connection, run_id: str, state: dict[str, Any]
    ) -> None:
        self._tx = tx
        self.run_id = run_id
        self.state = state
        self.report: str | None = None
        self.new_events: list[Event] = []

    def event(self, kind: str, **data: Any) -> None:
        (seq,) = self._tx.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE run_id = ?",
            (self.run_id,),
        ).fetchone()
        at = _now()
        payload = json.dumps(data, default=str)
        self._tx.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?)",
            (self.run_id, seq, at, kind, payload),
        )
        self.new_events.append(
            Event(seq=seq, at=at, type=kind, data=json.loads(payload))
        )

    def add_evidence(self, record: EvidenceRecord) -> bool:
        cursor = self._tx.execute(
            "INSERT OR IGNORE INTO evidence VALUES (?, ?, ?)",
            (self.run_id, record.id, record.model_dump_json()),
        )
        return cursor.rowcount == 1

    def start_action(
        self, action_id: str, step: int, key: str, record: dict[str, Any]
    ) -> None:
        self._tx.execute(
            "INSERT INTO actions VALUES (?, ?, ?, ?, 'started', ?, NULL)",
            (self.run_id, action_id, step, key, json.dumps(record, default=str)),
        )

    def finish_action(
        self, action_id: str, status: str, result: dict[str, Any] | None
    ) -> None:
        self._tx.execute(
            "UPDATE actions SET status = ?, result = ? WHERE run_id = ? "
            "AND action_id = ?",
            (
                status,
                json.dumps(result, default=str) if result is not None else None,
                self.run_id,
                action_id,
            ),
        )

    def abandon_started_actions(self) -> list[str]:
        rows = self._tx.execute(
            "SELECT action_id FROM actions WHERE run_id = ? AND status = 'started'",
            (self.run_id,),
        ).fetchall()
        self._tx.execute(
            "UPDATE actions SET status = 'abandoned' WHERE run_id = ? "
            "AND status = 'started'",
            (self.run_id,),
        )
        return [row[0] for row in rows]

    def reserve_attempt(self, purpose: str, estimated_input_tokens: int) -> int:
        (attempt,) = self._tx.execute(
            "SELECT COALESCE(MAX(attempt), 0) + 1 FROM attempts WHERE run_id = ?",
            (self.run_id,),
        ).fetchone()
        self._tx.execute(
            "INSERT INTO attempts VALUES (?, ?, ?, 'reserved', ?, NULL, ?, NULL, NULL)",
            (self.run_id, attempt, purpose, _now(), estimated_input_tokens),
        )
        return attempt

    def finish_attempt(
        self,
        attempt: int,
        status: str,
        *,
        usage: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        self._tx.execute(
            "UPDATE attempts SET status = ?, finished_at = ?, usage = ?, error = ? "
            "WHERE run_id = ? AND attempt = ?",
            (
                status,
                _now(),
                json.dumps(usage) if usage is not None else None,
                error,
                self.run_id,
                attempt,
            ),
        )

    def mark_unknown_attempts(self) -> list[int]:
        rows = self._tx.execute(
            "SELECT attempt FROM attempts WHERE run_id = ? AND status = 'reserved'",
            (self.run_id,),
        ).fetchall()
        self._tx.execute(
            "UPDATE attempts SET status = 'unknown', error = ? WHERE run_id = ? "
            "AND status = 'reserved'",
            ("The outcome was not recorded before the run stopped.", self.run_id),
        )
        return [row[0] for row in rows]

    def reserve_dispatch(
        self, kind: str, target: str, parent: int | None = None
    ) -> int:
        (seq,) = self._tx.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM dispatches WHERE run_id = ?",
            (self.run_id,),
        ).fetchone()
        self._tx.execute(
            "INSERT INTO dispatches VALUES (?, ?, ?, ?, ?, 'reserved', ?, NULL, NULL)",
            (self.run_id, seq, kind, target, parent, _now()),
        )
        return seq

    def settle_dispatch(self, seq: int, status: str, detail: str | None = None) -> None:
        self._tx.execute(
            "UPDATE dispatches SET status = ?, settled_at = ?, detail = ? "
            "WHERE run_id = ? AND seq = ? AND status = 'reserved'",
            (status, _now(), detail, self.run_id, seq),
        )

    def count_dispatches(self, kind: str) -> int:
        (count,) = self._tx.execute(
            "SELECT COUNT(*) FROM dispatches WHERE run_id = ? AND kind = ?",
            (self.run_id, kind),
        ).fetchone()
        return count

    def mark_uncertain_dispatches(self) -> list[int]:
        """Reserved rows whose outcome was never recorded: possibly sent."""
        rows = self._tx.execute(
            "SELECT seq FROM dispatches WHERE run_id = ? AND status = 'reserved'",
            (self.run_id,),
        ).fetchall()
        self._tx.execute(
            "UPDATE dispatches SET status = 'uncertain', detail = ? WHERE run_id = ? "
            "AND status = 'reserved'",
            ("The outcome was not recorded before the run stopped.", self.run_id),
        )
        return [row[0] for row in rows]

    def save_report(self, report: Investigation) -> None:
        self.report = report.model_dump_json()
