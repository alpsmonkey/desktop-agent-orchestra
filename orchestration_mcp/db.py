"""Orchestration MCP SQLite schema and migrations."""

from __future__ import annotations

import os
import sqlite3
import time
import uuid
from pathlib import Path

SCHEMA_VERSION = 1
PROTOCOL_VERSION = (Path(__file__).resolve().parent.parent / "protocol" / "VERSION").read_text(encoding="utf-8").strip()
DEFAULT_LEASE_TTL_MS = 600000
DEFAULT_ATTEMPT_BUDGET_MS = 3600000
DEFAULT_POLL_INTERVAL_MS = 30000
DEFAULT_UNVERIFIABLE_GRACE_MS = 300000


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def default_db_path() -> Path:
    env = os.environ.get("ORCHESTRATION_DB")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".orchestration" / "state.db"


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


MIGRATIONS: dict[int, str] = {
    1: """
        CREATE TABLE IF NOT EXISTS schema_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS task_groups (
            task_group_id TEXT PRIMARY KEY,
            dispatch_id TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            task TEXT NOT NULL,
            base_repository TEXT NOT NULL,
            base_commit TEXT NOT NULL,
            acceptance_spec TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            hard_deadline_at TEXT,
            queue_deadline_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS worker_runs (
            run_id TEXT PRIMARY KEY,
            task_group_id TEXT NOT NULL REFERENCES task_groups(task_group_id),
            worker_id TEXT NOT NULL,
            current_attempt INTEGER NOT NULL DEFAULT 1,
            execution_status TEXT NOT NULL DEFAULT 'PENDING',
            verification_status TEXT NOT NULL DEFAULT 'NOT_STARTED',
            cancellation_status TEXT NOT NULL DEFAULT 'NONE',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(task_group_id, worker_id)
        );

        CREATE TABLE IF NOT EXISTS attempts (
            run_id TEXT NOT NULL REFERENCES worker_runs(run_id),
            attempt_no INTEGER NOT NULL,
            worktree_dir TEXT NOT NULL,
            artifact_dir TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
            checkpoint_json TEXT NOT NULL DEFAULT '{}',
            started_at TEXT,
            submitted_at TEXT,
            terminal_at TEXT,
            manifest_hash TEXT,
            PRIMARY KEY(run_id, attempt_no)
        );

        CREATE TABLE IF NOT EXISTS leases (
            run_id TEXT NOT NULL REFERENCES worker_runs(run_id),
            attempt_no INTEGER NOT NULL,
            generation INTEGER NOT NULL,
            owner_token_hash TEXT,
            claim_request_id TEXT UNIQUE,
            worker_instance_id TEXT,
            expires_at TEXT NOT NULL,
            last_progress_at TEXT,
            released_at TEXT,
            PRIMARY KEY(run_id, attempt_no)
        );

        CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            task_group_id TEXT NOT NULL,
            run_id TEXT,
            attempt_no INTEGER,
            generation INTEGER,
            type TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS decision_requests (
            decision_id TEXT PRIMARY KEY,
            task_group_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            attempt_no INTEGER NOT NULL,
            claim_generation INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('QUESTION','APPROVAL')),
            question TEXT NOT NULL,
            context_json TEXT NOT NULL DEFAULT '{}',
            action_json TEXT NOT NULL DEFAULT '{}',
            input_hash TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
            answer_version INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            answered_at TEXT,
            UNIQUE(run_id, attempt_no, idempotency_key)
        );

        CREATE TABLE IF NOT EXISTS decision_answers (
            decision_id TEXT NOT NULL REFERENCES decision_requests(decision_id),
            answer_version INTEGER NOT NULL,
            answer TEXT NOT NULL,
            actor TEXT NOT NULL DEFAULT 'codex',
            idempotency_key TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(decision_id, answer_version)
        );

        CREATE TABLE IF NOT EXISTS artifacts (
            artifact_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            attempt_no INTEGER NOT NULL,
            name TEXT NOT NULL,
            path TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(run_id, attempt_no, name)
        );

        CREATE TABLE IF NOT EXISTS result_manifests (
            run_id TEXT NOT NULL,
            attempt_no INTEGER NOT NULL,
            manifest_hash TEXT NOT NULL,
            manifest_json TEXT NOT NULL,
            submitted_at TEXT NOT NULL,
            PRIMARY KEY(run_id, attempt_no)
        );

        CREATE TABLE IF NOT EXISTS verification_records (
            verification_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            attempt_no INTEGER NOT NULL,
            verdict TEXT NOT NULL,
            command TEXT NOT NULL,
            exit_code INTEGER,
            environment TEXT,
            log_summary TEXT,
            idempotency_key TEXT UNIQUE,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS idempotency_records (
            actor TEXT NOT NULL,
            operation TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            result_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            PRIMARY KEY(actor, operation, idempotency_key)
        );

        CREATE TABLE IF NOT EXISTS coordinator_ticks (
            coordinator_tick_id TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            lease_owner TEXT,
            lease_expires_at TEXT,
            created_at TEXT NOT NULL,
            completed_at TEXT
        );

        CREATE TABLE IF NOT EXISTS coordinator_leases (
            lease_key TEXT PRIMARY KEY,
            owner TEXT NOT NULL,
            expires_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS server_secrets (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS reconcile_decisions (
            reconcile_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            attempt_no INTEGER NOT NULL,
            decision TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            idempotency_key TEXT UNIQUE,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_worker_runs_group ON worker_runs(task_group_id);
        CREATE INDEX IF NOT EXISTS idx_events_group ON events(task_group_id, seq);
        CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, attempt_no);
        CREATE INDEX IF NOT EXISTS idx_decisions_run ON decision_requests(run_id, attempt_no, status);
        CREATE INDEX IF NOT EXISTS idx_idempotency_lookup ON idempotency_records(actor, operation, idempotency_key);
    """,
}


def migrate(conn: sqlite3.Connection) -> int:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    current = int(row["value"]) if row else 0
    for version in range(current + 1, SCHEMA_VERSION + 1):
        conn.executescript(MIGRATIONS[version])
        conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key,value) VALUES('schema_version',?)",
            (str(version),),
        )
    if current == 0:
        conn.execute("INSERT OR IGNORE INTO schema_meta(key,value) VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
    for meta_key, meta_value in (
        ("lease_ttl_ms", str(DEFAULT_LEASE_TTL_MS)),
        ("attempt_budget_ms", str(DEFAULT_ATTEMPT_BUDGET_MS)),
        ("poll_interval_ms", str(DEFAULT_POLL_INTERVAL_MS)),
        ("unverifiable_grace_ms", str(DEFAULT_UNVERIFIABLE_GRACE_MS)),
        ("protocol_version", PROTOCOL_VERSION),
    ):
        conn.execute("INSERT OR IGNORE INTO schema_meta(key,value) VALUES(?,?)", (meta_key, meta_value))
    guide_path = Path(__file__).resolve().parent.parent / "protocol" / "worker-guide.md"
    if guide_path.exists():
        guide_text = guide_path.read_text(encoding="utf-8")
        conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key,value) VALUES('worker_guide',?)",
            (guide_text,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key,value) VALUES('worker_guide_version',?)",
            (PROTOCOL_VERSION,),
        )
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta(key,value) VALUES('protocol_version',?)",
        (PROTOCOL_VERSION,),
    )
    conn.commit()
    return SCHEMA_VERSION


def get_meta_int(conn: sqlite3.Connection, key: str, fallback: int) -> int:
    row = conn.execute("SELECT value FROM schema_meta WHERE key=?", (key,)).fetchone()
    try:
        return int(row["value"]) if row else fallback
    except (TypeError, ValueError):
        return fallback


def ensure_server_secret(conn: sqlite3.Connection) -> str:
    meta_row = conn.execute("SELECT value FROM schema_meta WHERE key='server_secret'").fetchone()
    if meta_row:
        secret = meta_row["value"]
        conn.execute(
            "INSERT OR IGNORE INTO server_secrets(key,value) VALUES('owner_token_secret',?)",
            (secret,),
        )
        conn.commit()
        return secret
    row = conn.execute("SELECT value FROM server_secrets WHERE key='owner_token_secret'").fetchone()
    if row:
        secret = row["value"]
        conn.execute(
            "INSERT OR IGNORE INTO schema_meta(key,value) VALUES('server_secret',?)",
            (secret,),
        )
        conn.commit()
        return secret
    secret = uuid.uuid4().hex + uuid.uuid4().hex
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta(key,value) VALUES('server_secret',?)",
        (secret,),
    )
    conn.execute(
        "INSERT OR IGNORE INTO server_secrets(key,value) VALUES('owner_token_secret',?)",
        (secret,),
    )
    conn.commit()
    return secret
