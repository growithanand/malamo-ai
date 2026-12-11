"""Anonymous, temporary visitor sessions for a public workspace.

Each browser tab holds a random token and sends it with every API request.
The server stores only the token's SHA-256 digest, so the database never
holds a usable credential. Every chat, saved report and research run a
session creates is recorded against that digest, and every read or write
checks it: knowing another record's ID grants nothing.

A session ends after a period of inactivity, at a maximum age, or when the
visitor resets it. Its records are then deleted by a sweep that runs during
ordinary requests, so no background worker is needed. Records with no
owning session (for example, from local development before sessions
existed) are never listed or served.
"""

import hashlib
import secrets
import sqlite3
import time
from collections import deque
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Literal

SESSION_HEADER = "x-malamo-session"

type ItemKind = Literal["conversation", "report", "run"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS visitor_sessions (
    key TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS session_items (
    session TEXT NOT NULL,
    kind TEXT NOT NULL,
    item TEXT NOT NULL,
    PRIMARY KEY (session, kind, item)
);
CREATE INDEX IF NOT EXISTS session_items_item ON session_items (kind, item);
"""
# Recording every request would make each read a write; a session's
# activity is refreshed at most this often.
_TOUCH_SECONDS = 30.0


class SessionStoreError(Exception):
    """The session database could not be used."""


@dataclass(frozen=True)
class SessionPolicy:
    idle_seconds: float = 30 * 60
    max_seconds: float = 8 * 60 * 60
    # How often expired sessions are looked for and deleted.
    sweep_seconds: float = 5 * 60
    # Live sessions at once, across every visitor.
    max_active: int = 2000


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SessionStore:
    def __init__(
        self, path: Path, policy: SessionPolicy = SessionPolicy(), *, clock=time.time
    ):
        self.path = path
        self.policy = policy
        self.clock = clock
        self._sweep_lock = Lock()
        self._last_sweep = 0.0

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with (
                closing(sqlite3.connect(self.path, timeout=10)) as connection,
                connection,
            ):
                connection.executescript(_SCHEMA)
                yield connection
        except (OSError, sqlite3.Error) as exc:
            raise SessionStoreError(
                "The workspace session store is unavailable."
            ) from exc

    def _live(self, created_at: float, last_seen: float, now: float) -> bool:
        return (
            now - last_seen <= self.policy.idle_seconds
            and now - created_at <= self.policy.max_seconds
        )

    def _expiry_cutoffs(self, now: float) -> tuple[float, float]:
        return now - self.policy.idle_seconds, now - self.policy.max_seconds

    def active_count(self) -> int:
        idle, oldest = self._expiry_cutoffs(self.clock())
        with self._open() as connection:
            (count,) = connection.execute(
                "SELECT COUNT(*) FROM visitor_sessions "
                "WHERE last_seen >= ? AND created_at >= ?",
                (idle, oldest),
            ).fetchone()
        return count

    def create(self) -> str:
        """A new, empty session; returns the token the visitor will send."""
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self._open() as connection:
            connection.execute(
                "INSERT INTO visitor_sessions VALUES (?, ?, ?)",
                (_digest(token), now, now),
            )
        return token

    def resolve(self, token: str | None) -> str | None:
        """The session key for a live token, refreshing its activity."""
        if not token or len(token) > 128:
            return None
        key = _digest(token)
        now = self.clock()
        with self._open() as connection:
            row = connection.execute(
                "SELECT created_at, last_seen FROM visitor_sessions WHERE key = ?",
                (key,),
            ).fetchone()
            if row is None or not self._live(row[0], row[1], now):
                return None
            if now - row[1] >= _TOUCH_SECONDS:
                connection.execute(
                    "UPDATE visitor_sessions SET last_seen = ? WHERE key = ?",
                    (now, key),
                )
        return key

    def alive(self, key: str) -> bool:
        """Whether a session can still receive records; does not refresh it."""
        with self._open() as connection:
            row = connection.execute(
                "SELECT created_at, last_seen FROM visitor_sessions WHERE key = ?",
                (key,),
            ).fetchone()
        return row is not None and self._live(row[0], row[1], self.clock())

    def expires_at(self, key: str) -> tuple[float, float] | None:
        """When the session ends if idle from now, and at the latest."""
        with self._open() as connection:
            row = connection.execute(
                "SELECT created_at, last_seen FROM visitor_sessions WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        return row[1] + self.policy.idle_seconds, row[0] + self.policy.max_seconds

    def end(self, key: str) -> None:
        """Revoke a session at once; its records are deleted by purge."""
        with self._open() as connection:
            connection.execute("DELETE FROM visitor_sessions WHERE key = ?", (key,))

    # Ownership

    def own(self, key: str, kind: ItemKind, item: str) -> None:
        with self._open() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO session_items VALUES (?, ?, ?)",
                (key, kind, item),
            )

    def disown(self, key: str, kind: ItemKind, item: str) -> None:
        with self._open() as connection:
            connection.execute(
                "DELETE FROM session_items WHERE session = ? AND kind = ? AND item = ?",
                (key, kind, item),
            )

    def owns(self, key: str, kind: ItemKind, item: str) -> bool:
        with self._open() as connection:
            return bool(
                connection.execute(
                    "SELECT 1 FROM session_items WHERE session = ? AND kind = ? "
                    "AND item = ?",
                    (key, kind, item),
                ).fetchone()
            )

    def items(self, key: str, kind: ItemKind) -> set[str]:
        with self._open() as connection:
            rows = connection.execute(
                "SELECT item FROM session_items WHERE session = ? AND kind = ?",
                (key, kind),
            ).fetchall()
        return {row[0] for row in rows}

    def shared(self, key: str, kind: ItemKind, item: str) -> bool:
        """Whether another session also holds this item (identical reports)."""
        with self._open() as connection:
            return bool(
                connection.execute(
                    "SELECT 1 FROM session_items WHERE kind = ? AND item = ? "
                    "AND session != ?",
                    (kind, item, key),
                ).fetchone()
            )

    def release(self, key: str) -> None:
        with self._open() as connection:
            connection.execute("DELETE FROM session_items WHERE session = ?", (key,))

    # Expiry

    def due_for_sweep(self) -> bool:
        return self.clock() - self._last_sweep >= self.policy.sweep_seconds

    def expired(self) -> list[str]:
        """Ended or expired sessions that still hold records, and stale rows."""
        idle, oldest = self._expiry_cutoffs(self.clock())
        with self._open() as connection:
            connection.execute(
                "DELETE FROM visitor_sessions WHERE last_seen < ? OR created_at < ?",
                (idle, oldest),
            )
            rows = connection.execute(
                "SELECT DISTINCT session FROM session_items WHERE session NOT IN "
                "(SELECT key FROM visitor_sessions)"
            ).fetchall()
        return [row[0] for row in rows]

    @contextmanager
    def sweeping(self) -> Iterator[bool]:
        """Hold the sweep for one caller at a time; yields whether to run it."""
        if not self._sweep_lock.acquire(blocking=False):
            yield False
            return
        try:
            run = self.due_for_sweep()
            if run:
                self._last_sweep = self.clock()
            yield run
        finally:
            self._sweep_lock.release()


class RateLimiter:
    """At most `limit` events per key within a sliding window, in memory.

    Limits reset when the process restarts. That is acceptable for abuse
    protection on a single instance; the provider's spending limit remains
    the financial backstop.
    """

    def __init__(self, limit: int, window_seconds: float, *, clock=time.monotonic):
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self._events: dict[str, deque[float]] = {}
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        now = self.clock()
        with self._lock:
            if len(self._events) > 10_000:
                # Forget idle keys so the table stays small.
                self._events = {
                    k: v
                    for k, v in self._events.items()
                    if v and now - v[-1] < self.window
                }
            events = self._events.setdefault(key, deque())
            while events and now - events[0] >= self.window:
                events.popleft()
            if len(events) >= self.limit:
                return False
            events.append(now)
            return True
