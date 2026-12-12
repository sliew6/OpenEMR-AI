"""Durable application store: conversations, messages, provenance, audit, problem reports
(SRS-MVP-HIS-001..007, RSK-001)."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    conversation_id TEXT PRIMARY KEY,
    patient_id      TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    title           TEXT NOT NULL,
    encounter_id    TEXT,
    last_snapshot_hash TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conv_patient_user ON conversations (patient_id, user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    message_id      TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content         TEXT NOT NULL,
    aborted         INTEGER NOT NULL DEFAULT 0,
    sources_json    TEXT,
    findings_json   TEXT,
    verification_json TEXT,
    provenance_json TEXT,
    created_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_msg_conv_seq ON messages (conversation_id, seq);

CREATE TABLE IF NOT EXISTS audit_events (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        TEXT NOT NULL UNIQUE,
    timestamp       TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    patient_id      TEXT,
    action          TEXT NOT NULL,
    outcome         TEXT NOT NULL CHECK (outcome IN ('success', 'denied', 'error')),
    detail_json     TEXT,
    prev_hash       TEXT,
    row_hash        TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_events (timestamp DESC);

CREATE TABLE IF NOT EXISTS problem_reports (
    report_id       TEXT PRIMARY KEY,
    message_id      TEXT NOT NULL REFERENCES messages(message_id),
    user_id         TEXT NOT NULL,
    category        TEXT NOT NULL CHECK (category IN ('incorrect_value', 'wrong_patient', 'out_of_scope_advice', 'missing_data', 'other')),
    comment         TEXT,
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'triaged', 'closed')),
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_problem_status ON problem_reports (status, created_at DESC);
"""

AUDIT_ACTIONS = {
    "login", "logout", "auth_failed", "patient_search", "patient_view", "rag_sync", "rag_delete",
    "chat_query", "conversation_export", "conversation_delete", "problem_report", "authz_denied",
}
PROBLEM_CATEGORIES = {"incorrect_value", "wrong_patient", "out_of_scope_advice", "missing_data", "other"}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class AppStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._tx() as conn:
            conn.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def _read_conn(self) -> Iterator[sqlite3.Connection]:
        conn = self._conn()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _tx(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        conn = self._conn()
        try:
            if immediate:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def check(self) -> bool:
        try:
            with self._read_conn() as conn:
                conn.execute("SELECT 1 FROM conversations LIMIT 1")
            return True
        except sqlite3.Error:
            return False

    # --- conversations ---

    def create_conversation(self, patient_id: str, user_id: str, title: str) -> str:
        cid, now = str(uuid.uuid4()), utcnow()
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT INTO conversations (conversation_id, patient_id, user_id, title, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)", (cid, patient_id, user_id, title[:120], now, now))
        return cid

    def get_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE conversation_id = ?", (conversation_id,)).fetchone()
        return dict(row) if row else None

    def list_conversations(self, patient_id: str, user_id: str) -> list[dict[str, Any]]:
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT conversation_id, title, created_at, updated_at FROM conversations "
                "WHERE patient_id = ? AND user_id = ? ORDER BY updated_at DESC", (patient_id, user_id)).fetchall()
        return [dict(r) for r in rows]

    def get_messages(self, conversation_id: str) -> list[dict[str, Any]]:
        with self._read_conn() as conn:
            rows = conn.execute("SELECT * FROM messages WHERE conversation_id = ? ORDER BY seq", (conversation_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["aborted"] = bool(d["aborted"])
            for key in ("sources_json", "findings_json", "verification_json", "provenance_json"):
                d[key[:-5]] = json.loads(d.pop(key)) if d.get(key) else None
            out.append(d)
        return out

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT m.*, c.patient_id, c.user_id AS owner_id FROM messages m "
                "JOIN conversations c ON c.conversation_id = m.conversation_id WHERE m.message_id = ?",
                (message_id,)).fetchone()
        return dict(row) if row else None

    def delete_conversation(self, conversation_id: str) -> bool:
        with self._lock, self._tx() as conn:
            conn.execute("DELETE FROM problem_reports WHERE message_id IN "
                         "(SELECT message_id FROM messages WHERE conversation_id = ?)", (conversation_id,))
            cur = conn.execute("DELETE FROM conversations WHERE conversation_id = ?", (conversation_id,))
            return cur.rowcount > 0

    def append_exchange(
        self,
        conversation_id: str,
        user_text: str,
        assistant_text: str,
        *,
        aborted: bool = False,
        sources: list | None = None,
        findings: list | None = None,
        verification: dict | None = None,
        provenance: dict | None = None,
    ) -> str:
        """Persist the user message and the assistant message atomically (SRS-MVP-HIS-003)."""
        now = utcnow()
        mid_user, mid_asst = str(uuid.uuid4()), str(uuid.uuid4())
        with self._lock, self._tx(immediate=True) as conn:
            seq = (conn.execute("SELECT COALESCE(MAX(seq), 0) FROM messages WHERE conversation_id = ?",
                                (conversation_id,)).fetchone()[0])
            conn.execute(
                "INSERT INTO messages (message_id, conversation_id, seq, role, content, created_at) "
                "VALUES (?, ?, ?, 'user', ?, ?)", (mid_user, conversation_id, seq + 1, user_text, now))
            conn.execute(
                "INSERT INTO messages (message_id, conversation_id, seq, role, content, aborted, sources_json, "
                "findings_json, verification_json, provenance_json, created_at) "
                "VALUES (?, ?, ?, 'assistant', ?, ?, ?, ?, ?, ?, ?)",
                (mid_asst, conversation_id, seq + 2, assistant_text, int(aborted),
                 json.dumps(sources) if sources is not None else None,
                 json.dumps(findings) if findings is not None else None,
                 json.dumps(verification) if verification is not None else None,
                 json.dumps(provenance) if provenance is not None else None, now))
            snap = (provenance or {}).get("snapshot_hash")
            conn.execute(
                "UPDATE conversations SET updated_at = ?, last_snapshot_hash = COALESCE(?, last_snapshot_hash) "
                "WHERE conversation_id = ?", (now, snap, conversation_id))
        return mid_asst

    # --- audit ---

    def audit(self, user_id: str, action: str, outcome: str = "success", patient_id: str | None = None,
              detail: dict[str, Any] | None = None) -> None:
        """Append-only. `detail` must be non-PHI operational metadata."""
        if action not in AUDIT_ACTIONS:
            raise ValueError(f"unknown audit action {action}")
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT INTO audit_events (event_id, timestamp, user_id, patient_id, action, outcome, detail_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), utcnow(), user_id, patient_id, action, outcome, json.dumps(detail or {})))

    def query_audit(self, user_id: str | None = None, patient_id: str | None = None,
                    action: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        clauses, args = [], []
        for col, val in (("user_id", user_id), ("patient_id", patient_id), ("action", action)):
            if val:
                clauses.append(f"{col} = ?")
                args.append(val)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._read_conn() as conn:
            rows = conn.execute(f"SELECT * FROM audit_events {where} ORDER BY seq DESC LIMIT ?", (*args, min(limit, 1000))).fetchall()
        return [dict(r) for r in rows]

    # --- problem reports ---

    def add_problem_report(self, message_id: str, user_id: str, category: str, comment: str | None, max_chars: int) -> str:
        if category not in PROBLEM_CATEGORIES:
            raise ValueError("invalid category")
        rid = str(uuid.uuid4())
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT INTO problem_reports (report_id, message_id, user_id, category, comment, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)", (rid, message_id, user_id, category, (comment or "")[:max_chars] or None, utcnow()))
        return rid

    def list_problem_reports(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._read_conn() as conn:
            if status:
                rows = conn.execute("SELECT r.*, m.provenance_json FROM problem_reports r JOIN messages m ON m.message_id = r.message_id "
                                    "WHERE r.status = ? ORDER BY r.created_at DESC", (status,)).fetchall()
            else:
                rows = conn.execute("SELECT r.*, m.provenance_json FROM problem_reports r JOIN messages m ON m.message_id = r.message_id "
                                    "ORDER BY r.created_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["provenance"] = json.loads(d.pop("provenance_json")) if d.get("provenance_json") else None
            out.append(d)
        return out
