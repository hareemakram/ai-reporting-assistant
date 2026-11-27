"""Conversation history, persisted to a small SQLite database separate from the warehouse."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    mode         TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    llm_messages TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS turns (
    id              TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    idx             INTEGER NOT NULL,
    payload         TEXT NOT NULL,
    feedback        INTEGER,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_turns_conv ON turns(conversation_id, idx);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Conversation:
    id: str
    title: str
    mode: str
    created_at: str
    updated_at: str
    llm_messages: list[dict[str, Any]] = field(default_factory=list)
    turns: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "mode": self.mode, "created_at": self.created_at,
                "updated_at": self.updated_at, "turn_count": len(self.turns)}


class ConversationStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as conn:
            conn.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def create(self, title: str, mode: str) -> Conversation:
        now = _now()
        conv = Conversation(id=uuid.uuid4().hex[:16], title=title[:80], mode=mode, created_at=now, updated_at=now)
        with self._lock, self._conn() as conn:
            conn.execute("INSERT INTO conversations(id, title, mode, created_at, updated_at) VALUES (?,?,?,?,?)",
                         (conv.id, conv.title, mode, now, now))
        return conv

    def get(self, conv_id: str) -> Conversation | None:
        with self._conn() as conn:
            row = conn.execute("SELECT id, title, mode, created_at, updated_at, llm_messages FROM conversations "
                               "WHERE id = ?", (conv_id,)).fetchone()
            if not row:
                return None
            turns = [dict(json.loads(p), id=tid, feedback=fb) for tid, p, fb in conn.execute(
                "SELECT id, payload, feedback FROM turns WHERE conversation_id = ? ORDER BY idx", (conv_id,))]
        return Conversation(id=row[0], title=row[1], mode=row[2], created_at=row[3], updated_at=row[4],
                            llm_messages=json.loads(row[5]), turns=turns)

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT c.id, c.title, c.mode, c.created_at, c.updated_at, COUNT(t.id) FROM conversations c "
                "LEFT JOIN turns t ON t.conversation_id = c.id GROUP BY c.id ORDER BY c.updated_at DESC, "
                "c.rowid DESC LIMIT ?", (limit,)).fetchall()
        return [{"id": r[0], "title": r[1], "mode": r[2], "created_at": r[3], "updated_at": r[4], "turn_count": r[5]}
                for r in rows]

    def append_turn(self, conv: Conversation, turn: dict[str, Any]) -> dict[str, Any]:
        turn_id = uuid.uuid4().hex[:16]
        now = _now()
        turn = dict(turn, id=turn_id, created_at=now, feedback=None)
        with self._lock, self._conn() as conn:
            idx = conn.execute("SELECT COALESCE(MAX(idx), -1) + 1 FROM turns WHERE conversation_id = ?",
                               (conv.id,)).fetchone()[0]
            conn.execute("INSERT INTO turns(id, conversation_id, idx, payload, created_at) VALUES (?,?,?,?,?)",
                         (turn_id, conv.id, idx, json.dumps(turn, default=str), now))
            conn.execute("UPDATE conversations SET updated_at = ?, llm_messages = ? WHERE id = ?",
                         (now, json.dumps(conv.llm_messages, default=str), conv.id))
        conv.turns.append(turn)
        conv.updated_at = now
        return turn

    def set_feedback(self, turn_id: str, rating: int) -> bool:
        with self._lock, self._conn() as conn:
            cur = conn.execute("UPDATE turns SET feedback = ? WHERE id = ?", (rating, turn_id))
            return cur.rowcount > 0

    def delete(self, conv_id: str) -> bool:
        with self._lock, self._conn() as conn:
            conn.execute("DELETE FROM turns WHERE conversation_id = ?", (conv_id,))
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
            return cur.rowcount > 0
