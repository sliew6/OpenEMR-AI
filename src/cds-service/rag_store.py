from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

BASE_DIR = Path(__file__).resolve().parent
RAG_DATA_DIR = Path(os.getenv("RAG_DATA_DIR", str(BASE_DIR / "data" / "rag" / "patients"))).resolve()
FASTEMBED_MODEL = os.getenv("FASTEMBED_MODEL", "BAAI/bge-small-en-v1.5")
FASTEMBED_CACHE_DIR = Path(
    os.getenv("FASTEMBED_CACHE_DIR", str(BASE_DIR / "data" / "fastembed_cache"))
).resolve()

_EMBEDDER_LOCK = threading.Lock()
_EMBEDDER_INSTANCE: Any = None


@dataclass(slots=True)
class ChunkRecord:
    chunk_id: str
    resource_type: str
    resource_id: str
    effective_date: str
    title: str
    text: str
    content_hash: str


def make_content_hash(title: str, text: str) -> str:
    return hashlib.sha256(f"{title}\n{text}".encode("utf-8")).hexdigest()


def get_patient_db_path(patient_id: str) -> Path:
    """Resolve a strictly isolated per-patient SQLite database path."""
    cleaned = patient_id.strip()
    if not cleaned:
        raise ValueError("patient_id must not be empty")

    # Preserve readable alphanumeric/dash/underscore IDs while preventing path traversal
    if re.fullmatch(r"[A-Za-z0-9._-]+", cleaned) and cleaned not in (".", "..") and ".." not in cleaned:
        filename = f"{cleaned}.db"
    else:
        safe_prefix = re.sub(r"[^A-Za-z0-9_-]+", "_", cleaned).strip("_")[:32] or "patient"
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:12]
        filename = f"{safe_prefix}_{digest}.db"

    RAG_DATA_DIR.mkdir(parents=True, exist_ok=True)
    candidate = (RAG_DATA_DIR / filename).resolve()
    if candidate.parent != RAG_DATA_DIR:
        raise ValueError("Invalid patient_id path resolution")
    return candidate


def get_embedder() -> Any:
    """Lazily initialize the local CPU fastembed model."""
    global _EMBEDDER_INSTANCE
    if _EMBEDDER_INSTANCE is not None:
        return _EMBEDDER_INSTANCE

    with _EMBEDDER_LOCK:
        if _EMBEDDER_INSTANCE is None:
            from fastembed import TextEmbedding

            FASTEMBED_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            _EMBEDDER_INSTANCE = TextEmbedding(
                model_name=FASTEMBED_MODEL,
                cache_dir=str(FASTEMBED_CACHE_DIR),
            )
    return _EMBEDDER_INSTANCE


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = arr / norm
    return arr


def embed_texts(texts: list[str]) -> list[np.ndarray]:
    if not texts:
        return []
    embedder = get_embedder()
    vectors = list(embedder.embed(texts))
    return [_l2_normalize(v) for v in vectors]


def embed_query(query: str) -> np.ndarray:
    embedder = get_embedder()
    if hasattr(embedder, "query_embed"):
        vectors = list(embedder.query_embed(query))
    else:
        vectors = list(embedder.embed([query]))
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
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chunks (
            chunk_id TEXT PRIMARY KEY,
            resource_type TEXT NOT NULL,
            resource_id TEXT NOT NULL,
            effective_date TEXT NOT NULL,
            title TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            text TEXT NOT NULL,
            embedding BLOB NOT NULL
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            chunk_id UNINDEXED,
            title,
            text,
            tokenize='porter unicode61'
        );
        """
    )


def sync_patient_chunks(
    patient_id: str,
    records: list[ChunkRecord],
    snapshot_text: str,
    counts: dict[str, int],
    patient_card: dict[str, Any],
) -> dict[str, Any]:
    """Incrementally embed and persist chunks into the patient's isolated SQLite DB."""
    db_path = get_patient_db_path(patient_id)
    now_iso = datetime.now(timezone.utc).isoformat()

    with _connect_db(db_path) as conn:
        _ensure_schema(conn)

        existing_rows = conn.execute("SELECT chunk_id, content_hash FROM chunks").fetchall()
        existing_hashes = {row["chunk_id"]: row["content_hash"] for row in existing_rows}

        incoming_ids = {rec.chunk_id for rec in records}
        removed_ids = [cid for cid in existing_hashes if cid not in incoming_ids]
        to_upsert = [rec for rec in records if existing_hashes.get(rec.chunk_id) != rec.content_hash]

        # Compute embeddings before opening write lock transactions where possible
        vectors = embed_texts([f"{rec.title}\n{rec.text}" for rec in to_upsert]) if to_upsert else []

        for cid in removed_ids:
            conn.execute("DELETE FROM chunks WHERE chunk_id = ?", (cid,))
            conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (cid,))

        for rec, vec in zip(to_upsert, vectors):
            vec_bytes = np.asarray(vec, dtype=np.float32).tobytes()
            conn.execute(
                """
                INSERT INTO chunks (chunk_id, resource_type, resource_id, effective_date, title, content_hash, text, embedding)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chunk_id) DO UPDATE SET
                    resource_type = excluded.resource_type,
                    resource_id = excluded.resource_id,
                    effective_date = excluded.effective_date,
                    title = excluded.title,
                    content_hash = excluded.content_hash,
                    text = excluded.text,
                    embedding = excluded.embedding
                """,
                (
                    rec.chunk_id,
                    rec.resource_type,
                    rec.resource_id,
                    rec.effective_date,
                    rec.title,
                    rec.content_hash,
                    rec.text,
                    vec_bytes,
                ),
            )
            conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (rec.chunk_id,))
            conn.execute(
                "INSERT INTO chunks_fts (chunk_id, title, text) VALUES (?, ?, ?)",
                (rec.chunk_id, rec.title, rec.text),
            )

        meta_updates = {
            "last_synced_at": now_iso,
            "embedding_model": FASTEMBED_MODEL,
            "snapshot_text": snapshot_text,
            "counts_json": json.dumps(counts),
            "patient_json": json.dumps(patient_card),
        }
        for key, value in meta_updates.items():
            conn.execute(
                """
                INSERT INTO meta (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
        conn.commit()

    return {
        "patient_id": patient_id,
        "db_file": db_path.name,
        "embedding_model": FASTEMBED_MODEL,
        "total_chunks": len(records),
        "added_or_updated": len(to_upsert),
        "removed": len(removed_ids),
        "unchanged": len(records) - len(to_upsert),
        "last_synced_at": now_iso,
    }


def get_index_status(patient_id: str) -> dict[str, Any]:
    db_path = get_patient_db_path(patient_id)
    if not db_path.exists():
        return {
            "indexed": False,
            "patient_id": patient_id,
            "chunk_count": 0,
            "last_synced_at": None,
            "embedding_model": FASTEMBED_MODEL,
            "snapshot": None,
            "counts": None,
            "patient": None,
        }

    with _connect_db(db_path) as conn:
        _ensure_schema(conn)
        chunk_count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        meta_rows = {
            row["key"]: row["value"]
            for row in conn.execute("SELECT key, value FROM meta").fetchall()
        }

    counts = json.loads(meta_rows["counts_json"]) if "counts_json" in meta_rows else None
    patient = json.loads(meta_rows["patient_json"]) if "patient_json" in meta_rows else None

    return {
        "indexed": "last_synced_at" in meta_rows,
        "patient_id": patient_id,
        "chunk_count": int(chunk_count),
        "last_synced_at": meta_rows.get("last_synced_at"),
        "embedding_model": meta_rows.get("embedding_model", FASTEMBED_MODEL),
        "snapshot": meta_rows.get("snapshot_text"),
        "counts": counts,
        "patient": patient,
    }


def delete_patient_index(patient_id: str) -> bool:
    db_path = get_patient_db_path(patient_id)
    deleted = False
    for suffix in ("", "-wal", "-shm"):
        target = Path(f"{db_path}{suffix}")
        if target.exists():
            target.unlink()
            if suffix == "":
                deleted = True
    return deleted


def _build_fts_query(query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9]{2,}", query)
    # Deduplicate while preserving order; limit terms so FTS5 stays fast
    seen: set[str] = set()
    unique_tokens: list[str] = []
    for tok in tokens:
        lower = tok.lower()
        if lower not in seen:
            seen.add(lower)
            unique_tokens.append(f'"{lower}"')
        if len(unique_tokens) >= 12:
            break
    return " OR ".join(unique_tokens)


def hybrid_search(patient_id: str, query: str, top_k: int = 6) -> list[dict[str, Any]]:
    """Run dense cosine + SQLite FTS5 BM25 hybrid retrieval with Reciprocal Rank Fusion."""
    db_path = get_patient_db_path(patient_id)
    if not db_path.exists():
        return []

    with _connect_db(db_path) as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT chunk_id, resource_type, resource_id, effective_date, title, text, embedding FROM chunks"
        ).fetchall()
        if not rows:
            return []

        fts_ranks: dict[str, int] = {}
        fts_query = _build_fts_query(query)
        if fts_query:
            try:
                fts_rows = conn.execute(
                    """
                    SELECT chunk_id, bm25(chunks_fts) AS rank_score
                    FROM chunks_fts
                    WHERE chunks_fts MATCH ?
                    ORDER BY rank_score ASC
                    LIMIT 50
                    """,
                    (fts_query,),
                ).fetchall()
                for idx, r in enumerate(fts_rows, start=1):
                    fts_ranks[r["chunk_id"]] = idx
            except sqlite3.OperationalError:
                fts_ranks = {}

    q_vec = embed_query(query)
    q_dim = q_vec.shape[0]

    valid_indices: list[int] = []
    vectors: list[np.ndarray] = []
    for i, row in enumerate(rows):
        vec = np.frombuffer(row["embedding"], dtype=np.float32)
        if vec.shape[0] == q_dim:
            valid_indices.append(i)
            vectors.append(vec)

    cosine_scores: dict[str, float] = {}
    dense_ranks: dict[str, int] = {}
    if vectors:
        matrix = np.vstack(vectors)
        sims = matrix @ q_vec
        order = np.argsort(-sims)
        for rank_idx, pos in enumerate(order, start=1):
            row = rows[valid_indices[int(pos)]]
            cid = row["chunk_id"]
            cosine_scores[cid] = float(sims[int(pos)])
            dense_ranks[cid] = rank_idx

    # Reciprocal Rank Fusion (k=60) combining dense + FTS5 lexical hits
    rrf_k = 60.0
    scored: list[tuple[float, sqlite3.Row]] = []
    for row in rows:
        cid = row["chunk_id"]
        rrf_score = 0.0
        if cid in dense_ranks:
            rrf_score += 1.0 / (rrf_k + dense_ranks[cid])
        if cid in fts_ranks:
            rrf_score += 1.0 / (rrf_k + fts_ranks[cid])
        # Small cosine tie-breaker
        rrf_score += max(cosine_scores.get(cid, 0.0), 0.0) * 1e-4
        scored.append((rrf_score, row))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    results: list[dict[str, Any]] = []
    for score, row in scored[:top_k]:
        cid = row["chunk_id"]
        results.append(
            {
                "chunk_id": cid,
                "resource_type": row["resource_type"],
                "resource_id": row["resource_id"],
                "effective_date": row["effective_date"],
                "title": row["title"],
                "text": row["text"],
                "score": round(float(score), 6),
                "cosine": round(cosine_scores.get(cid, 0.0), 4),
                "fts_rank": fts_ranks.get(cid),
            }
        )
    return results
