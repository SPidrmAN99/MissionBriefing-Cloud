"""Persistent local vector store, isolated from source documents and graph artifacts."""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from local_embeddings import LocalEmbeddingModel


@dataclass(frozen=True)
class VectorRecord:
    record_id: str
    conversation_id: str
    source_id: str
    kind: str
    text: str
    metadata: dict


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    return dot / (left_norm * right_norm) if left_norm and right_norm else 0.0


class SQLiteVectorIndex:
    def __init__(self, path: Path):
        self.path = path.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS vector_records(
                    record_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, source_id TEXT NOT NULL,
                    kind TEXT NOT NULL, text TEXT NOT NULL, vector_json TEXT NOT NULL, metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS embedding_models(
                    conversation_id TEXT PRIMARY KEY, model_json TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_vector_scope ON vector_records(conversation_id,kind);
                CREATE INDEX IF NOT EXISTS idx_vector_source ON vector_records(source_id);
            """)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def records_for_conversation(self, conversation_id: str) -> list[VectorRecord]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM vector_records WHERE conversation_id=?", (conversation_id,)).fetchall()
        return [VectorRecord(row["record_id"], row["conversation_id"], row["source_id"], row["kind"],
                             row["text"], json.loads(row["metadata_json"])) for row in rows]

    def model_for_conversation(self, conversation_id: str) -> LocalEmbeddingModel | None:
        with self._connect() as db:
            row = db.execute("SELECT model_json FROM embedding_models WHERE conversation_id=?", (conversation_id,)).fetchone()
        return LocalEmbeddingModel.from_dict(json.loads(row[0])) if row else None

    def rebuild_conversation(self, conversation_id: str, records: Sequence[VectorRecord]) -> dict:
        kept = [record for record in records if record.text.strip()]
        model = LocalEmbeddingModel.fit([record.text for record in kept])
        with self._connect() as db:
            db.execute("DELETE FROM vector_records WHERE conversation_id=?", (conversation_id,))
            db.executemany("""
                INSERT INTO vector_records(record_id,conversation_id,source_id,kind,text,vector_json,metadata_json)
                VALUES(?,?,?,?,?,?,?)
            """, [(record.record_id, record.conversation_id, record.source_id, record.kind, record.text,
                    json.dumps(model.embed(record.text)), json.dumps(record.metadata, ensure_ascii=False))
                   for record in kept])
            db.execute("INSERT INTO embedding_models(conversation_id,model_json,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) "
                       "ON CONFLICT(conversation_id) DO UPDATE SET model_json=excluded.model_json,updated_at=CURRENT_TIMESTAMP",
                       (conversation_id, json.dumps(model.to_dict(), ensure_ascii=False)))
        return {"records": len(kept), "dimension": 1024, "algorithm": "cooccurrence-ppmi-hash-v1"}

    def search(self, conversation_id: str, embedding: Sequence[float], *, kinds: Sequence[str], limit: int) -> list[dict]:
        if not kinds or limit < 1:
            return []
        placeholders = ",".join("?" for _ in kinds)
        with self._connect() as db:
            rows = db.execute(f"SELECT * FROM vector_records WHERE conversation_id=? AND kind IN ({placeholders})",
                              (conversation_id, *kinds)).fetchall()
        matches = []
        for row in rows:
            vector = json.loads(row["vector_json"])
            similarity = _cosine(embedding, vector)
            matches.append({"record_id": row["record_id"], "conversation_id": row["conversation_id"],
                            "source_id": row["source_id"], "kind": row["kind"], "text": row["text"],
                            "similarity": similarity, "metadata": json.loads(row["metadata_json"])})
        matches.sort(key=lambda item: item["similarity"], reverse=True)
        return matches[:limit]

    def delete_source(self, source_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM vector_records WHERE source_id=?", (source_id,))

    def delete_conversation(self, conversation_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM vector_records WHERE conversation_id=?", (conversation_id,))
            db.execute("DELETE FROM embedding_models WHERE conversation_id=?", (conversation_id,))


def create_vector_index(provider: str, path: Path) -> SQLiteVectorIndex:
    if provider != "sqlite":
        raise ValueError("Only the local SQLite vector index is implemented; a future Azure AI Search adapter can implement the same interface.")
    return SQLiteVectorIndex(path)
