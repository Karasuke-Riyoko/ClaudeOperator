"""SQLite database initialization and connection helpers with FTS5 support."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from workforce import get_default_db_path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL UNIQUE,
    file_name TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    file_mtime REAL NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    page_count INTEGER NOT NULL DEFAULT 0,
    table_count INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    extracted_text TEXT NOT NULL DEFAULT '',
    tables_json TEXT NOT NULL DEFAULT '[]',
    summary_json TEXT NOT NULL DEFAULT '',
    summary_model TEXT NOT NULL DEFAULT '',
    dedup_of_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_documents_sha256 ON documents(sha256);
CREATE INDEX IF NOT EXISTS idx_documents_type ON documents(doc_type);

CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
    title,
    source_path,
    extracted_text,
    tables_json,
    summary_json,
    content='documents',
    content_rowid='id',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS documents_ai AFTER INSERT ON documents BEGIN
    INSERT INTO documents_fts(rowid, title, source_path, extracted_text, tables_json, summary_json)
    VALUES (new.id, new.title, new.source_path, new.extracted_text, new.tables_json, new.summary_json);
END;

CREATE TRIGGER IF NOT EXISTS documents_ad AFTER DELETE ON documents BEGIN
    INSERT INTO documents_fts(documents_fts, rowid, title, source_path, extracted_text, tables_json, summary_json)
    VALUES ('delete', old.id, old.title, old.source_path, old.extracted_text, old.tables_json, old.summary_json);
END;

CREATE TRIGGER IF NOT EXISTS documents_au AFTER UPDATE ON documents BEGIN
    INSERT INTO documents_fts(documents_fts, rowid, title, source_path, extracted_text, tables_json, summary_json)
    VALUES ('delete', old.id, old.title, old.source_path, old.extracted_text, old.tables_json, old.summary_json);
    INSERT INTO documents_fts(rowid, title, source_path, extracted_text, tables_json, summary_json)
    VALUES (new.id, new.title, new.source_path, new.extracted_text, new.tables_json, new.summary_json);
END;

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    task_type TEXT NOT NULL DEFAULT 'general',
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'scheduled', 'failed', 'cancelled', 'needs_review')),
    priority INTEGER NOT NULL DEFAULT 5,
    concurrency_group TEXT NOT NULL DEFAULT 'default',
    schedule_expr TEXT NOT NULL DEFAULT '',
    next_run_at TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '',
    error_text TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_prio ON tasks(status, priority, id);

CREATE TABLE IF NOT EXISTS desktop_lease (
    slot INTEGER PRIMARY KEY CHECK(slot = 1), holder TEXT NOT NULL, client_type TEXT NOT NULL,
    task_id INTEGER, acquired_at REAL NOT NULL, heartbeat REAL NOT NULL, expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS desktop_intents (
    id INTEGER PRIMARY KEY, holder TEXT NOT NULL, task_id INTEGER, action TEXT NOT NULL,
    target TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_intents_task ON desktop_intents(task_id,state);

CREATE TABLE IF NOT EXISTS action_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    task_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    decided_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS task_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    """Resolve explicit or default SQLite database path."""
    if db_path is None:
        return get_default_db_path()
    return Path(db_path).expanduser().resolve()


class _ClosingConnection(sqlite3.Connection):
    """SQLite connection that closes its handle when exiting a with-block."""

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> bool | None:
        try:
            return super().__exit__(exc_type, exc_val, exc_tb)  # type: ignore[arg-type]
        finally:
            self.close()


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Open a configured SQLite connection and ensure schema exists."""
    target = resolve_db_path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=10.0, factory=_ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(SCHEMA_SQL)
    old = conn.execute("SELECT sql FROM sqlite_master WHERE name='tasks'").fetchone()[0]
    if "'needs_review'" not in old:
        # SQLite cannot alter a CHECK constraint. Rebuild in one writer transaction,
        # preserving ids, sequence, task history, and foreign-key references.
        conn.execute("PRAGMA foreign_keys=OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT sql FROM sqlite_master WHERE name='tasks'").fetchone()[0]
            if "'needs_review'" not in old:
                sequence = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='tasks'").fetchone()
                sql = SCHEMA_SQL.split("CREATE TABLE IF NOT EXISTS tasks (", 1)[1].split(");", 1)[0]
                conn.execute("CREATE TABLE tasks_new (" + sql + ")")
                conn.execute("INSERT INTO tasks_new SELECT * FROM tasks")
                conn.execute("DROP TABLE tasks")
                conn.execute("ALTER TABLE tasks_new RENAME TO tasks")
                conn.execute("CREATE INDEX idx_tasks_status_prio ON tasks(status,priority,id)")
                if sequence:
                    conn.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name='tasks'", (sequence[0],))
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            raise
        conn.execute("PRAGMA foreign_keys=ON")
    return conn
