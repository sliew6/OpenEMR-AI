"""Per-patient, per-access-class SQLite RAG store (SRS-MVP-DAT-005/006, SEC-009/010/015, OPS-003)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

BASE_DIR = Path(__file__).resolve().parent
RAG_DATA_DIR = Path(os.getenv("RAG_DATA_DIR", str(BASE_DIR / "data" / "rag" / "patients"))).resolve()
FASTEMBED_MODEL = os.getenv("FASTEMBED_MODEL", "BAAI/bge-small-en-v1.5")
FASTEMBED_CACHE_DIR = Path(os.getenv("FASTEMBED_CACHE_DIR", str(BASE_DIR / "data" / "fastembed_cache"))).resolve()

PATIENT_ID_RE = re.compile(r"^[A-Za-z0-9.-]{1,64}$")
ACCESS_CLASS_RE = re.compile(r"^[a-z0-9_-]{1,32}$")

_EMBEDDER_LOCK = threading.Lock()
_EMBEDDER_INSTANCE: Any = None
_EMBED_OVERRIDE: tuple[Callable[[list[str]], list[np.ndarray]], Callable[[str], np.ndarray]] | None = None
_WRITE_LOCKS: dict[str, threading.Lock] = {}
_WRITE_LOCKS_GUARD = threading.Lock()


def configure(rag_dir: Path, model: str, cache_dir: Path) -> None:
    """Point the store at the configured directories/model (called once at startup)."""
    global RAG_DATA_DIR, FASTEMBED_MODEL, FASTEMBED_CACHE_DIR, _EMBEDDER_INSTANCE
    RAG_DATA_DIR = Path(rag_dir).resolve()
    FASTEMBED_MODEL = model
    FASTEMBED_CACHE_DIR = Path(cache_dir).resolve()
    _EMBEDDER_INSTANCE = None


def set_embedding_override(
    embed_texts_fn: Callable[[list[str]], list[np.ndarray]] | None,
    embed_query_fn: Callable[[str], np.ndarray] | None = None,
) -> None:
    """Test hook: replace the real embedder with a deterministic fake."""
    global _EMBED_OVERRIDE
    if embed_texts_fn is None:
        _EMBED_OVERRIDE = None
    else:
        _EMBED_OVERRIDE = (embed_texts_fn, embed_query_fn or (lambda q: embed_texts_fn([q])[0]))


@dataclass(slots=True)
class ChunkRecord:
    chunk_id: str
    resource_type: str
    resource_id: str
    effective_date: str
    title: str
    text: str
    content_hash: str
    resource_ids: list[str] = field(default_factory=list)


@dataclass
class IndexMeta:
    """Everything stored alongside an index at sync time (read back without touching FHIR)."""
    snapshot: str = ""
    snapshot_hash: str = ""
    counts: dict[str, int] = field(default_factory=dict)
    patient: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    structured: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


def make_content_hash(title: str, text: str) -> str:
    return hashlib.sha256(f"{title}\n{text}".encode("utf-8")).hexdigest()


def _validate(patient_id: str, access_class: str) -> None:
    if not PATIENT_ID_RE.fullmatch(patient_id or ""):
        raise ValueError("invalid patient_id")
    if not ACCESS_CLASS_RE.fullmatch(access_class or ""):
        raise ValueError("invalid access_class")


def get_patient_db_path(patient_id: str, access_class: str = "default") -> Path:
    """Resolve an isolated `<patient_id>.<access_class>.db` path (SRS-MVP-SEC-015)."""
    _validate(patient_id, access_class)
    RAG_DATA_DIR.mkdir(parents=True, exist_ok=True)
    candidate = (RAG_DATA_DIR / f"{patient_id}.{access_class}.db").resolve()
    if candidate.parent != RAG_DATA_DIR:
        raise ValueError("Invalid path resolution")
    return candidate


def _write_lock(key: str) -> threading.Lock:
    with _WRITE_LOCKS_GUARD:
        return _WRITE_LOCKS.setdefault(key, threading.Lock())


def get_embedder() -> Any:
    global _EMBEDDER_INSTANCE
    if _EMBEDDER_INSTANCE is not None:
        return _EMBEDDER_INSTANCE
    with _EMBEDDER_LOCK:
        if _EMBEDDER_INSTANCE is None:
            from fastembed import TextEmbedding

            FASTEMBED_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            _EMBEDDER_INSTANCE = TextEmbedding(model_name=FASTEMBED_MODEL, cache_dir=str(FASTEMBED_CACHE_DIR))
    return _EMBEDDER_INSTANCE


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    return arr / norm if norm > 0.0 else arr


def embed_texts(texts: list[str]) -> list[np.ndarray]:
    if not texts:
        return []
    if _EMBED_OVERRIDE:
        return [_l2_normalize(v) for v in _EMBED_OVERRIDE[0](texts)]
    return [_l2_normalize(v) for v in get_embedder().embed(texts)]


def embed_query(query: str) -> np.ndarray:
    if _EMBED_OVERRIDE:
        return _l2_normalize(_EMBED_OVERRIDE[1](query))
    embedder = get_embedder()
    vectors = list(embedder.query_embed(query)) if hasattr(embedder, "query_embed") else list(embedder.embed([query]))
    return _l2_normalize(vectors[0])


def _connect_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS chunks (
            chunk_id TEXT PRIMARY KEY,
            resource_type TEXT NOT NULL,
            resource_id TEXT NOT NULL,
            effective_date TEXT NOT NULL,
            title TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            text TEXT NOT NULL,
            embedding BLOB NOT NULL,
            resource_ids_json TEXT NOT NULL DEFAULT '[]'
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            chunk_id UNINDEXED, title, text, tokenize='porter unicode61'
        );
        """
    )
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(chunks)").fetchall()}
    if "resource_ids_json" not in cols:  # migrate indexes created by the pre-MVP build
        conn.execute("ALTER TABLE chunks ADD COLUMN resource_ids_json TEXT NOT NULL DEFAULT '[]'")


def sync_patient_chunks(
    patient_id: str,
    records: list[ChunkRecord],
    meta: IndexMeta,
    access_class: str = "default",
) -> dict[str, Any]:
    """Incrementally embed and persist chunks in ONE transaction (readers never see half a sync)."""
    db_path = get_patient_db_path(patient_id, access_class)
    now_iso = datetime.now(timezone.utc).isoformat()

    with _write_lock(db_path.name):
        conn = _connect_db(db_path)
        try:
            _ensure_schema(conn)
            existing = {r["chunk_id"]: r["content_hash"] for r in conn.execute("SELECT chunk_id, content_hash FROM chunks")}
            incoming_ids = {rec.chunk_id for rec in records}
            removed_ids = [cid for cid in existing if cid not in incoming_ids]
            to_upsert = [rec for rec in records if existing.get(rec.chunk_id) != rec.content_hash]
            vectors = embed_texts([f"{rec.title}\n{rec.text}" for rec in to_upsert])  # before the write txn

            meta_updates = {
                "last_synced_at": now_iso,
                "embedding_model": FASTEMBED_MODEL,
                "snapshot_text": meta.snapshot,
                "snapshot_hash": meta.snapshot_hash,
                "counts_json": json.dumps(meta.counts),
                "patient_json": json.dumps(meta.patient),
                "warnings_json": json.dumps(meta.warnings),
                "findings_json": json.dumps(meta.findings),
                "structured_json": json.dumps(meta.structured),
            }
            conn.execute("BEGIN IMMEDIATE")
            try:
                for cid in removed_ids:
                    conn.execute("DELETE FROM chunks WHERE chunk_id = ?", (cid,))
                    conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (cid,))
                for rec, vec in zip(to_upsert, vectors):
                    conn.execute(
                        """
                        INSERT INTO chunks (chunk_id, resource_type, resource_id, effective_date, title,
                                            content_hash, text, embedding, resource_ids_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(chunk_id) DO UPDATE SET
                            resource_type=excluded.resource_type, resource_id=excluded.resource_id,
                            effective_date=excluded.effective_date, title=excluded.title,
                            content_hash=excluded.content_hash, text=excluded.text,
                            embedding=excluded.embedding, resource_ids_json=excluded.resource_ids_json
                        """,
                        (rec.chunk_id, rec.resource_type, rec.resource_id, rec.effective_date, rec.title,
                         rec.content_hash, rec.text, np.asarray(vec, dtype=np.float32).tobytes(),
                         json.dumps(rec.resource_ids or [rec.resource_id])),
                    )
                    conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (rec.chunk_id,))
                    conn.execute("INSERT INTO chunks_fts (chunk_id, title, text) VALUES (?, ?, ?)",
                                 (rec.chunk_id, rec.title, rec.text))
                for key, value in meta_updates.items():
                    conn.execute(
                        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, value),
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    return {
        "patient_id": patient_id,
        "access_class": access_class,
        "embedding_model": FASTEMBED_MODEL,
        "total_chunks": len(records),
        "added_or_updated": len(to_upsert),
        "removed": len(removed_ids),
        "unchanged": len(records) - len(to_upsert),
        "last_synced_at": now_iso,
    }


def get_index_status(patient_id: str, access_class: str = "default") -> dict[str, Any]:
    db_path = get_patient_db_path(patient_id, access_class)
    empty = {
        "indexed": False, "patient_id": patient_id, "access_class": access_class, "chunk_count": 0,
        "last_synced_at": None, "embedding_model": FASTEMBED_MODEL, "snapshot": None, "snapshot_hash": None,
        "counts": None, "patient": None, "warnings": [], "findings": [], "structured": {},
    }
    if not db_path.exists():
        return empty
    conn = _connect_db(db_path)
    try:
        _ensure_schema(conn)
        chunk_count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        meta_rows = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    finally:
        conn.close()

    def _j(key: str, default: Any) -> Any:
        return json.loads(meta_rows[key]) if key in meta_rows else default

    return {
        "indexed": "last_synced_at" in meta_rows,
        "patient_id": patient_id,
        "access_class": access_class,
        "chunk_count": int(chunk_count),
        "last_synced_at": meta_rows.get("last_synced_at"),
        "embedding_model": meta_rows.get("embedding_model", FASTEMBED_MODEL),
        "snapshot": meta_rows.get("snapshot_text"),
        "snapshot_hash": meta_rows.get("snapshot_hash"),
        "counts": _j("counts_json", None),
        "patient": _j("patient_json", None),
        "warnings": _j("warnings_json", []),
        "findings": _j("findings_json", []),
        "structured": _j("structured_json", {}),
    }


def delete_patient_index(patient_id: str) -> bool:
    """Remove EVERY access-class index of the patient, with -wal/-shm files (SRS-MVP-SEC-009)."""
    if not PATIENT_ID_RE.fullmatch(patient_id or ""):
        raise ValueError("invalid patient_id")
    deleted = False
    if not RAG_DATA_DIR.exists():
        return False
    pattern = re.compile(rf"^{re.escape(patient_id)}\.[a-z0-9_-]{{1,32}}\.db$")
    for path in list(RAG_DATA_DIR.iterdir()):
        if pattern.fullmatch(path.name):
            with _write_lock(path.name):
                for suffix in ("", "-wal", "-shm"):
                    target = Path(f"{path}{suffix}")
                    if target.exists():
                        target.unlink()
                        deleted = deleted or suffix == ""
    return deleted


def _build_fts_query(query: str) -> str:
    seen: set[str] = set()
    tokens: list[str] = []
    for tok in re.findall(r"[A-Za-z0-9]{2,}", query):
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            tokens.append(f'"{low}"')
        if len(tokens) >= 12:
            break
    return " OR ".join(tokens)


def hybrid_search(patient_id: str, query: str, top_k: int = 6, access_class: str = "default") -> list[dict[str, Any]]:
    """Dense cosine + FTS5 BM25 with Reciprocal Rank Fusion, within one patient/access-class index only."""
    db_path = get_patient_db_path(patient_id, access_class)
    if not db_path.exists():
        return []
    conn = _connect_db(db_path)
    try:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT chunk_id, resource_type, resource_id, effective_date, title, text, embedding, resource_ids_json FROM chunks"
        ).fetchall()
        if not rows:
            return []
        fts_ranks: dict[str, int] = {}
        fts_query = _build_fts_query(query)
        if fts_query:
            try:
                for idx, r in enumerate(conn.execute(
                    "SELECT chunk_id, bm25(chunks_fts) AS s FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY s ASC LIMIT 50",
                    (fts_query,),
                ).fetchall(), start=1):
                    fts_ranks[r["chunk_id"]] = idx
            except sqlite3.OperationalError:
                fts_ranks = {}
    finally:
        conn.close()

    q_vec = embed_query(query)
    q_dim = q_vec.shape[0]
    valid: list[int] = []
    vectors: list[np.ndarray] = []
    for i, row in enumerate(rows):
        vec = np.frombuffer(row["embedding"], dtype=np.float32)
        if vec.shape[0] == q_dim:
            valid.append(i)
            vectors.append(vec)

    cosine: dict[str, float] = {}
    dense_ranks: dict[str, int] = {}
    if vectors:
        sims = np.vstack(vectors) @ q_vec
        for rank_idx, pos in enumerate(np.argsort(-sims), start=1):
            row = rows[valid[int(pos)]]
            cosine[row["chunk_id"]] = float(sims[int(pos)])
            dense_ranks[row["chunk_id"]] = rank_idx

    k = 60.0
    scored = []
    for row in rows:
        cid = row["chunk_id"]
        score = 0.0
        if cid in dense_ranks:
            score += 1.0 / (k + dense_ranks[cid])
        if cid in fts_ranks:
            score += 1.0 / (k + fts_ranks[cid])
        score += max(cosine.get(cid, 0.0), 0.0) * 1e-4
        scored.append((score, row))
    scored.sort(key=lambda p: p[0], reverse=True)

    out = []
    for score, row in scored[:top_k]:
        cid = row["chunk_id"]
        ids = json.loads(row["resource_ids_json"] or "[]") or [row["resource_id"]]
        out.append({
            "chunk_id": cid, "resource_type": row["resource_type"], "resource_id": row["resource_id"],
            "resource_ids": ids, "effective_date": row["effective_date"], "title": row["title"],
            "text": row["text"], "score": round(float(score), 6), "cosine": round(cosine.get(cid, 0.0), 4),
            "fts_rank": fts_ranks.get(cid),
        })
    return out
