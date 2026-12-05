"""Read-only UserPromptSubmit gate for the dedicated Qoder Worker automation."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MARKER = "[QODER-WORKER-AUTOMATION]"
SCHEMA_VERSION = "1"
DEFAULT_DB = Path.home() / ".orchestration" / "state.db"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _open_read_only(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f"authoritative database is missing: {path}")
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=3000")
    return conn


def _find_claimable_run(conn: sqlite3.Connection) -> sqlite3.Row | None:
    version = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    if version is None or version["value"] != SCHEMA_VERSION:
        raise RuntimeError("authoritative database schema_version is absent or incompatible")
    now = _now()
    return conn.execute(
        """SELECT r.run_id FROM worker_runs r
        WHERE r.worker_id='qoder'
          AND r.execution_status IN ('PENDING','READY','WAITING_CODEX')
          AND r.cancellation_status='NONE'
          AND NOT EXISTS (
              SELECT 1 FROM leases l
              WHERE l.run_id=r.run_id AND l.attempt_no=r.current_attempt
                AND l.released_at IS NULL AND l.expires_at>?
          )
          AND NOT (
              r.execution_status IN ('RUNNING','READY') AND EXISTS (
                  SELECT 1 FROM leases l
                  WHERE l.run_id=r.run_id AND l.attempt_no=r.current_attempt
                    AND l.released_at IS NULL AND l.expires_at<=?
              )
          )
          AND NOT EXISTS (
              SELECT 1 FROM decision_requests d
              WHERE d.run_id=r.run_id AND d.attempt_no=r.current_attempt
                AND d.status='PENDING'
          )
        ORDER BY r.created_at LIMIT 1""",
        (now, now),
    ).fetchone()


def _append_log(entry: dict[str, Any]) -> None:
    path = Path(os.environ.get("QODER_QUEUE_GATE_LOG") or PROJECT_ROOT / "probe" / "qoder" / "evidence" / "queue-gate.jsonl")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=True, separators=(",", ":")) + "\n")
    except OSError as exc:
        print(f"QUEUE_PREFLIGHT_LOG_ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)


def main() -> int:
    started = time.monotonic()
    try:
        event: Any = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, UnicodeError):
        print("{}")
        return 0

    if not isinstance(event, dict):
        print("{}")
        return 0
    prompt = str(event.get("prompt", ""))
    if event.get("hook_event_name") != "UserPromptSubmit" or not prompt.lstrip().startswith(MARKER):
        print("{}")
        return 0

    db_path = Path(os.environ.get("ORCHESTRATION_DB") or DEFAULT_DB).expanduser()
    try:
        conn = _open_read_only(db_path)
        try:
            candidate = _find_claimable_run(conn)
        finally:
            conn.close()
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        _append_log({
            "timestamp": _now(),
            "event": "UserPromptSubmit",
            "session_id": event.get("session_id"),
            "decision": "ERROR",
            "error_type": type(exc).__name__,
            "error": str(exc),
            "db_path": str(db_path),
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
        })
        print(f"QUEUE_PREFLIGHT_ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    if candidate is None:
        _append_log({
            "timestamp": _now(),
            "event": "UserPromptSubmit",
            "session_id": event.get("session_id"),
            "decision": "NO_TASK",
            "db_path": str(db_path),
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
        })
        print(json.dumps({
            "continue": False,
            "stopReason": "NO_TASK",
            "suppressOutput": True,
        }, separators=(",", ":")))
        return 0

    _append_log({
        "timestamp": _now(),
        "event": "UserPromptSubmit",
        "session_id": event.get("session_id"),
        "decision": "ALLOW",
        "run_id": candidate["run_id"],
        "db_path": str(db_path),
        "duration_ms": round((time.monotonic() - started) * 1000, 1),
    })
    print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
