"""Database protocol and SQLite adapter; app tables remain outside blob storage."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Protocol


class Database(Protocol):
    def connect(self): ...
    def initialize(self) -> None: ...


class SQLiteDatabase:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def initialize(self) -> None:
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY,title TEXT NOT NULL,active_source_id TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY,conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,name TEXT NOT NULL,source_ref TEXT NOT NULL,source_file TEXT,output_dir TEXT NOT NULL DEFAULT '',metadata_json TEXT NOT NULL,created_at TEXT NOT NULL,storage_prefix TEXT,source_object_key TEXT);
                CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY,conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,source_id TEXT,role TEXT NOT NULL,content TEXT NOT NULL,citations_json TEXT NOT NULL DEFAULT '[]',assets_json TEXT NOT NULL DEFAULT '[]',created_at TEXT NOT NULL,attachments_json TEXT NOT NULL DEFAULT '[]',web_sources_json TEXT NOT NULL DEFAULT '[]',activities_json TEXT NOT NULL DEFAULT '[]',analysis_summary TEXT NOT NULL DEFAULT '',model_name TEXT);
                CREATE INDEX IF NOT EXISTS idx_conversations_updated ON conversations(updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_sources_conversation ON sources(conversation_id,created_at);
                CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id,created_at);
            """)
            migrations = {
                "sources": (("storage_prefix", "TEXT"), ("source_object_key", "TEXT")),
                "messages": (("attachments_json", "TEXT NOT NULL DEFAULT '[]'"),
                             ("web_sources_json", "TEXT NOT NULL DEFAULT '[]'"),
                             ("activities_json", "TEXT NOT NULL DEFAULT '[]'"),
                             ("analysis_summary", "TEXT NOT NULL DEFAULT ''"),
                             ("model_name", "TEXT")),
            }
            for table, columns in migrations.items():
                current = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                for name, definition in columns:
                    if name not in current:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def create_database(provider: str, path: Path) -> Database:
    if provider != "sqlite":
        raise ValueError(f"Database provider '{provider}' is not available; SQLite is the local adapter.")
    return SQLiteDatabase(path)
