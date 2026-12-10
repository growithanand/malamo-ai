"""Explore conversations stored in the workspace's SQLite database.

The server owns conversation state: each conversation keeps its complete
message history, its research context (a company or saved report), the
company list it is browsing, and the learning topics it has touched. Only a
bounded, recent slice of that history is sent to Gemini (``context_turns``).

MALAMO is a single shared workspace: everyone who can open it (on loopback,
or with the hosted workspace's shared password) sees the same conversations.
Conversation IDs are random identifiers, not access credentials.
"""

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_hex
from typing import Any, Literal

from pydantic import BaseModel, Field

from malamo.assistant import AssistantAnswer, ConversationTurn
from malamo.gemini import estimate_tokens

CONVERSATION_ID = re.compile(r"[a-f0-9]{32}")
MAX_MESSAGES = 400
TITLE_LENGTH = 60
# Each answer in the model's context is a summary of what was shown.
TURN_SUMMARY_LENGTH = 1500

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    title_source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    state TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS conversations_recent ON conversations (updated_at);
CREATE TABLE IF NOT EXISTS conversation_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL
        REFERENCES conversations (id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    created_at TEXT NOT NULL,
    text TEXT NOT NULL,
    action TEXT,
    answer TEXT,
    summary TEXT
);
CREATE INDEX IF NOT EXISTS conversation_messages_order
    ON conversation_messages (conversation_id, id);
"""

NEW_TITLE = "New chat"


class ConversationError(Exception):
    """The conversation store cannot be read or written."""


class ConversationNotFound(ConversationError):
    pass


class ConversationState(BaseModel):
    """What a conversation remembers between turns, apart from its messages."""

    context: dict[str, Any] = Field(default_factory=lambda: {"kind": "unscoped"})
    # How the context is shown, e.g. "Apple Inc. (AAPL)".
    context_label: str | None = None
    browse: dict[str, Any] | None = None
    topics: list[str] = Field(default_factory=list)
    performance_measure: str | None = None


class ConversationSummary(BaseModel):
    id: str
    title: str
    created_at: datetime
    updated_at: datetime
    message_count: int
    context: dict[str, Any]


class Message(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    created_at: datetime
    text: str
    action: str | None = None
    answer: dict[str, Any] | None = None


def derive_title(text: str) -> str:
    """A short title from the first question: its first sentence, trimmed."""
    text = " ".join(text.split())
    first = re.split(r"(?<=[.?!])\s", text, maxsplit=1)[0].rstrip(" .?!")
    if len(first) > TITLE_LENGTH:
        first = first[: TITLE_LENGTH + 1].rsplit(" ", 1)[0].rstrip(",;:-") + "…"
    if not first:
        return NEW_TITLE
    return first[0].upper() + first[1:]


def answer_summary(answer: AssistantAnswer) -> str:
    """The text of a reply as the model will see it in later turns."""
    parts = [answer.message, answer.general_explanation or ""]
    parts += [claim.text for claim in answer.claims]
    if answer.companies:
        parts.append(
            "Companies shown: "
            + ", ".join(f"{item.name} ({item.ticker})" for item in answer.companies)
        )
    if answer.proposal:
        parts.append(
            f"Research proposal for {answer.proposal.issuer.ticker}: "
            f"{answer.proposal.question}"
        )
    text = " ".join(part.strip() for part in parts if part and part.strip())
    return text[:TURN_SUMMARY_LENGTH]


def recent_context(
    turns: list[ConversationTurn], *, token_budget: int, max_turns: int
) -> list[ConversationTurn]:
    """The newest turns that fit the budget, oldest first.

    Turns are kept whole: the newest turn that does not fit ends the window,
    so the model never sees a gap in the middle of the conversation.
    """
    kept: list[ConversationTurn] = []
    used = 0
    for turn in reversed(turns[-max_turns:] if max_turns else []):
        cost = estimate_tokens(len(turn.question) + len(turn.answer))
        if used + cost > token_budget:
            break
        kept.append(turn)
        used += cost
    return kept[::-1]


def _now() -> str:
    return datetime.now(UTC).isoformat()


class ConversationStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with (
                closing(sqlite3.connect(self.path, timeout=10)) as connection,
                connection,
            ):
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA foreign_keys = ON")
                connection.executescript(_SCHEMA)
                yield connection
        except ConversationError:
            raise
        except (OSError, sqlite3.Error) as exc:
            raise ConversationError("Cannot access saved conversations.") from exc

    @staticmethod
    def _summary(row: sqlite3.Row) -> ConversationSummary:
        return ConversationSummary(
            id=row["id"],
            title=row["title"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            message_count=row["message_count"],
            context=json.loads(row["state"])["context"],
        )

    def _row(self, connection: sqlite3.Connection, conversation_id: str):
        if not CONVERSATION_ID.fullmatch(conversation_id):
            raise ConversationNotFound("This conversation is unavailable.")
        row = connection.execute(
            """
            SELECT c.*, (
                SELECT COUNT(*) FROM conversation_messages m
                WHERE m.conversation_id = c.id
            ) AS message_count
            FROM conversations c WHERE c.id = ?
            """,
            (conversation_id,),
        ).fetchone()
        if row is None:
            raise ConversationNotFound("This conversation is unavailable.")
        return row

    def create(
        self, state: ConversationState | None = None, title: str | None = None
    ) -> ConversationSummary:
        conversation_id = token_hex(16)
        now = _now()
        state = state or ConversationState()
        with self._open() as connection:
            connection.execute(
                """
                INSERT INTO conversations
                    (id, title, title_source, created_at, updated_at, state)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    title or NEW_TITLE,
                    "context" if title else "auto",
                    now,
                    now,
                    state.model_dump_json(),
                ),
            )
            return self._summary(self._row(connection, conversation_id))

    def recent(self) -> list[ConversationSummary]:
        with self._open() as connection:
            rows = connection.execute(
                """
                SELECT c.*, COUNT(m.id) AS message_count
                FROM conversations c
                LEFT JOIN conversation_messages m ON m.conversation_id = c.id
                GROUP BY c.id
                ORDER BY c.updated_at DESC, c.id
                """
            ).fetchall()
        return [self._summary(row) for row in rows]

    def get(self, conversation_id: str) -> ConversationSummary:
        with self._open() as connection:
            return self._summary(self._row(connection, conversation_id))

    def state(self, conversation_id: str) -> ConversationState:
        with self._open() as connection:
            row = self._row(connection, conversation_id)
        return ConversationState.model_validate_json(row["state"])

    def messages(self, conversation_id: str) -> list[Message]:
        with self._open() as connection:
            self._row(connection, conversation_id)
            rows = connection.execute(
                """
                SELECT id, role, created_at, text, action, answer
                FROM conversation_messages WHERE conversation_id = ? ORDER BY id
                """,
                (conversation_id,),
            ).fetchall()
        return [
            Message(
                **{key: row[key] for key in ("id", "role", "created_at", "text")},
                action=row["action"],
                answer=json.loads(row["answer"]) if row["answer"] else None,
            )
            for row in rows
        ]

    def turns(self, conversation_id: str) -> list[ConversationTurn]:
        """Question-and-answer pairs from this conversation only."""
        with self._open() as connection:
            self._row(connection, conversation_id)
            rows = connection.execute(
                """
                SELECT role, text, summary FROM conversation_messages
                WHERE conversation_id = ? ORDER BY id
                """,
                (conversation_id,),
            ).fetchall()
        turns, question = [], None
        for row in rows:
            if row["role"] == "user":
                question = row["text"]
            elif question is not None:
                turns.append(
                    ConversationTurn(question=question[:600], answer=row["summary"])
                )
                question = None
        return turns

    def rename(self, conversation_id: str, title: str) -> ConversationSummary:
        title = " ".join(title.split())[:120]
        if not title:
            raise ValueError("Enter a title for this chat.")
        with self._open() as connection:
            self._row(connection, conversation_id)
            connection.execute(
                "UPDATE conversations SET title = ?, title_source = 'user' "
                "WHERE id = ?",
                (title, conversation_id),
            )
            return self._summary(self._row(connection, conversation_id))

    def update_state(self, conversation_id: str, state: ConversationState) -> None:
        with self._open() as connection:
            self._row(connection, conversation_id)
            connection.execute(
                "UPDATE conversations SET state = ?, updated_at = ? WHERE id = ?",
                (state.model_dump_json(), _now(), conversation_id),
            )

    def delete(self, conversation_id: str) -> None:
        with self._open() as connection:
            self._row(connection, conversation_id)
            connection.execute(
                "DELETE FROM conversations WHERE id = ?", (conversation_id,)
            )

    def record_turn(
        self,
        conversation_id: str,
        *,
        question: str,
        action: str,
        answer: AssistantAnswer,
        state: ConversationState,
    ) -> list[Message]:
        """Store a completed question and reply together, in one transaction."""
        now = _now()
        with self._open() as connection:
            row = self._row(connection, conversation_id)
            if row["message_count"] + 2 > MAX_MESSAGES:
                raise ConversationError(
                    "This chat is full. Start a new chat to continue."
                )
            if row["title_source"] == "auto" and row["message_count"] == 0:
                connection.execute(
                    "UPDATE conversations SET title = ? WHERE id = ?",
                    (derive_title(question), conversation_id),
                )
            connection.execute(
                "UPDATE conversations SET updated_at = ?, state = ? WHERE id = ?",
                (now, state.model_dump_json(), conversation_id),
            )
            ids = []
            for role, text, payload, summary in (
                ("user", question, None, None),
                (
                    "assistant",
                    answer.message,
                    answer.model_dump_json(),
                    answer_summary(answer),
                ),
            ):
                cursor = connection.execute(
                    """
                    INSERT INTO conversation_messages (
                        conversation_id, role, created_at, text, action,
                        answer, summary
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (conversation_id, role, now, text, action, payload, summary),
                )
                ids.append(cursor.lastrowid)
        return [
            Message(
                id=ids[0], role="user", created_at=now, text=question, action=action
            ),
            Message(
                id=ids[1],
                role="assistant",
                created_at=now,
                text=answer.message,
                answer=answer.model_dump(mode="json"),
            ),
        ]
