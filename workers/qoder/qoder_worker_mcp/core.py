"""Qoder Worker data core for the desktop orchestration protocol."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from orchestration_mcp.version import PROTOCOL_VERSION, read_protocol_resource, validate_protocol_version

WORKER_ID = "qoder"
SCHEMA_VERSION = "1"
DEFAULT_LEASE_TTL_MS = 600000

REQUIRED_TABLES = {
    "schema_meta",
    "task_groups",
    "worker_runs",
    "attempts",
    "leases",
    "events",
    "decision_requests",
    "decision_answers",
    "artifacts",
    "result_manifests",
    "verification_records",
    "idempotency_records",
}


class ProtocolError(Exception):
    def __init__(self, code: str, message: str = ""):
        self.code = code
        self.message = message or code
        super().__init__(f"{code}: {message}" if message else code)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _resolve_db_path(path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path or os.environ.get("ORCHESTRATION_DB") or Path.home() / ".orchestration" / "state.db").expanduser()


def open_worker_db(path: str | os.PathLike[str] | None = None, *, bootstrap: bool = False) -> sqlite3.Connection:
    db_path = _resolve_db_path(path)
    if not bootstrap and not db_path.exists():
        raise ProtocolError("DB_NOT_INITIALIZED", f"authoritative database is missing: {db_path}")
    if bootstrap:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    if bootstrap:
        conn.executescript(read_protocol_resource("schema.sql"))
        conn.execute("INSERT OR IGNORE INTO schema_meta(key,value) VALUES('schema_version',?)", (SCHEMA_VERSION,))
        conn.execute("INSERT OR IGNORE INTO schema_meta(key,value) VALUES('protocol_version',?)", (PROTOCOL_VERSION,))
        if conn.execute("SELECT 1 FROM schema_meta WHERE key='server_secret'").fetchone() is None:
            conn.execute(
                "INSERT INTO schema_meta(key,value) VALUES('server_secret',?)",
                (uuid.uuid4().hex + uuid.uuid4().hex,),
            )
        conn.commit()

    try:
        version_row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    except sqlite3.Error:
        conn.close()
        raise ProtocolError("DB_NOT_INITIALIZED", "schema_meta is absent; run Codex orchestration migration first") from None
    if version_row is None:
        conn.close()
        raise ProtocolError("DB_NOT_INITIALIZED", "schema_meta.schema_version is absent")
    if version_row["value"] != SCHEMA_VERSION:
        conn.close()
        raise ProtocolError("SCHEMA_INCOMPATIBLE", f"schema_version={version_row['value']} expected {SCHEMA_VERSION}")

    protocol_row = conn.execute("SELECT value FROM schema_meta WHERE key='protocol_version'").fetchone()
    try:
        validate_protocol_version(protocol_row["value"] if protocol_row else None)
    except ValueError as exc:
        conn.close()
        raise ProtocolError("PROTOCOL_INCOMPATIBLE", str(exc)) from None

    tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    missing = REQUIRED_TABLES - tables
    if missing:
        conn.close()
        raise ProtocolError("DB_NOT_INITIALIZED", f"missing tables: {', '.join(sorted(missing))}")
    if conn.execute("SELECT value FROM schema_meta WHERE key='server_secret'").fetchone() is None:
        conn.close()
        raise ProtocolError("DB_NOT_INITIALIZED", "schema_meta.server_secret is absent")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise


def _meta_int(conn: sqlite3.Connection, key: str, fallback: int) -> int:
    row = conn.execute("SELECT value FROM schema_meta WHERE key=?", (key,)).fetchone()
    try:
        return int(row["value"]) if row else fallback
    except (TypeError, ValueError):
        return fallback


def _has_pending_decisions(conn: sqlite3.Connection, run_id: str, attempt_no: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM decision_requests WHERE run_id=? AND attempt_no=? AND status='PENDING' LIMIT 1",
        (run_id, attempt_no),
    ).fetchone() is not None


def _contains_path(candidate: str, root: str) -> bool:
    resolved = os.path.realpath(candidate)
    base = os.path.realpath(root)
    try:
        relative = os.path.relpath(resolved, base)
    except ValueError:
        return False
    return relative == "." or (not relative.startswith("..") and not os.path.isabs(relative))


def _append_event(
    conn: sqlite3.Connection,
    task_group_id: str,
    run_id: str,
    attempt_no: int,
    generation: int,
    event_type: str,
    payload: dict[str, Any] | None = None,
) -> int:
    cursor = conn.execute(
        "INSERT INTO events(task_group_id,run_id,attempt_no,generation,type,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
        (task_group_id, run_id, attempt_no, generation, event_type, _canonical(payload or {}), _now()),
    )
    return int(cursor.lastrowid)


class WorkerCore:
    def __init__(self, conn: sqlite3.Connection, worker_id: str = WORKER_ID):
        self.conn = conn
        self.worker_id = worker_id
        self.secret = str(conn.execute("SELECT value FROM schema_meta WHERE key='server_secret'").fetchone()["value"])
        self.lease_ttl_ms = _meta_int(conn, "lease_ttl_ms", DEFAULT_LEASE_TTL_MS)

    def _token(self, run_id: str, attempt_no: int, claim_request_id: str) -> str:
        return _sha256_text(f"{run_id}:{attempt_no}:{claim_request_id}:{self.secret}")

    def _expiry(self, extend_ms: int | None = None, current_expires_at: str | None = None) -> str:
        ttl = max(min(extend_ms or self.lease_ttl_ms, self.lease_ttl_ms), 1)
        now = datetime.now(timezone.utc)
        base = now
        if current_expires_at:
            try:
                base = max(_parse_time(current_expires_at), now)
            except ValueError:
                base = now
        return (base + timedelta(milliseconds=ttl)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    def _renew(self, run_id: str, attempt_no: int) -> None:
        lease = self.conn.execute(
            "SELECT expires_at FROM leases WHERE run_id=? AND attempt_no=? AND released_at IS NULL",
            (run_id, attempt_no),
        ).fetchone()
        if not lease:
            return
        self.conn.execute(
            "UPDATE leases SET expires_at=?, last_progress_at=? WHERE run_id=? AND attempt_no=? AND released_at IS NULL",
            (self._expiry(current_expires_at=lease["expires_at"]), _now(), run_id, attempt_no),
        )

    def _record_idempotency(self, operation: str, key: str, args: dict[str, Any]) -> dict[str, Any] | None:
        run_id = str(args.get("run_id") or "claim")
        attempt_no = int(args.get("attempt_no") or 0)
        actor = f"worker:{self.worker_id}:{run_id}:{attempt_no}"
        request_hash = _sha256_text(_canonical({"operation": operation, "args": args}))
        row = self.conn.execute(
            "SELECT result_json FROM idempotency_records WHERE actor=? AND operation=? AND idempotency_key=?",
            (actor, operation, key),
        ).fetchone()
        if row:
            stored = json.loads(row["result_json"])
            if stored.get("_content_hash") != request_hash:
                raise ProtocolError("IDEMPOTENCY_CONFLICT", "same idempotency key carries different arguments")
            return stored.get("result")
        return None

    def _store_idempotency(self, operation: str, key: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        run_id = str(args.get("run_id") or "claim")
        attempt_no = int(args.get("attempt_no") or 0)
        actor = f"worker:{self.worker_id}:{run_id}:{attempt_no}"
        request_hash = _sha256_text(_canonical({"operation": operation, "args": args}))
        self.conn.execute(
            "INSERT OR REPLACE INTO idempotency_records(actor,operation,idempotency_key,result_json,created_at) VALUES(?,?,?,?,?)",
            (actor, operation, key, _canonical({"_content_hash": request_hash, "result": result}), _now()),
        )

    def _sweep_expired_leases(self, worker_id: str) -> None:
        now = _now()
        rows = self.conn.execute(
            """SELECT l.run_id,l.attempt_no,l.generation,wr.task_group_id,wr.execution_status
            FROM leases l JOIN worker_runs wr ON wr.run_id=l.run_id
            WHERE wr.worker_id=? AND l.released_at IS NULL AND l.expires_at<?
            AND wr.current_attempt=l.attempt_no AND wr.execution_status IN ('RUNNING','READY')""",
            (worker_id, now),
        ).fetchall()
        for lease in rows:
            self.conn.execute(
                "UPDATE worker_runs SET execution_status='RECONCILING',updated_at=? WHERE run_id=?",
                (now, lease["run_id"]),
            )
            self.conn.execute(
                "UPDATE attempts SET status='RECONCILING',terminal_at=? WHERE run_id=? AND attempt_no=?",
                (now, lease["run_id"], lease["attempt_no"]),
            )
            _append_event(
                self.conn,
                lease["task_group_id"],
                lease["run_id"],
                lease["attempt_no"],
                lease["generation"],
                "LEASE_EXPIRED",
                {
                    "run_id": lease["run_id"],
                    "attempt_no": lease["attempt_no"],
                    "generation": lease["generation"],
                    "previous_execution_status": lease["execution_status"],
                },
            )

    def _claim_response(self, run_id: str, attempt_no: int, lease: sqlite3.Row, token: str) -> dict[str, Any]:
        run = self.conn.execute("SELECT * FROM worker_runs WHERE run_id=?", (run_id,)).fetchone()
        group = self.conn.execute("SELECT task,base_repository,base_commit,acceptance_spec FROM task_groups WHERE task_group_id=?", (run["task_group_id"],)).fetchone()
        attempt = self.conn.execute("SELECT worktree_dir,artifact_dir,checkpoint_json FROM attempts WHERE run_id=? AND attempt_no=?", (run_id, attempt_no)).fetchone()
        decisions = self.conn.execute(
            """SELECT d.decision_id,d.kind,d.status,d.question,d.answer_version,a.answer
            FROM decision_requests d
            LEFT JOIN decision_answers a ON a.decision_id=d.decision_id AND a.answer_version=d.answer_version
            WHERE d.run_id=? AND d.attempt_no=? AND d.status='ANSWERED'
            ORDER BY d.created_at""",
            (run_id, attempt_no),
        ).fetchall()
        guide_row = self.conn.execute("SELECT value FROM schema_meta WHERE key='worker_guide'").fetchone()
        guide_version_row = self.conn.execute("SELECT value FROM schema_meta WHERE key='worker_guide_version'").fetchone()
        response = {
            "run_id": run_id,
            "task_group_id": run["task_group_id"],
            "attempt_no": attempt_no,
            "generation": lease["generation"],
            "owner_token": token,
            "lease_expires_at": lease["expires_at"],
            "execution_status": run["execution_status"],
            "task": group["task"],
            "base_repository": group["base_repository"],
            "base_commit": group["base_commit"],
            "acceptance_spec": group["acceptance_spec"],
            "worktree": attempt["worktree_dir"],
            "artifact_dir": attempt["artifact_dir"],
            "checkpoint": json.loads(attempt["checkpoint_json"] or "{}"),
            "pending_decisions": [dict(row) for row in decisions],
            "context_policy": "IGNORE_SESSION_HISTORY_AND_MEMORY: 本响应的 task/acceptance_spec/checkpoint/pending_decisions 是本轮唯一事实源",
        }
        if guide_row is not None:
            response["guide"] = guide_row["value"]
        if guide_version_row is not None:
            response["guide_version"] = guide_version_row["value"]
        return response

    def claim_or_resume(self, args: dict[str, Any]) -> dict[str, Any]:
        worker_id = args.get("worker_id") or self.worker_id
        claim_request_id = args.get("claim_request_id")
        if worker_id != self.worker_id:
            raise ProtocolError("WRONG_WORKER", f"{self.worker_id} Worker MCP only serves worker_id={self.worker_id}")
        if not claim_request_id:
            raise ProtocolError("CLAIM_REQUEST_REQUIRED", "claim_request_id is required")

        with transaction(self.conn):
            self._sweep_expired_leases(worker_id)
            now = _now()
            recovery = self.conn.execute(
                "SELECT run_id,attempt_no,owner_token_hash FROM leases WHERE claim_request_id=? AND released_at IS NULL AND expires_at>?",
                (claim_request_id, now),
            ).fetchone()
            if recovery:
                token = self._token(recovery["run_id"], recovery["attempt_no"], claim_request_id)
                if token == recovery["owner_token_hash"]:
                    lease = self.conn.execute(
                        "SELECT * FROM leases WHERE run_id=? AND attempt_no=?",
                        (recovery["run_id"], recovery["attempt_no"]),
                    ).fetchone()
                    return self._claim_response(recovery["run_id"], recovery["attempt_no"], lease, token)
                raise ProtocolError("FENCE_REJECTED", "claim_request_id belongs to a different owner")

            target_run_id = args.get("run_id")
            reconciling = self.conn.execute(
                "SELECT run_id FROM worker_runs WHERE worker_id=? AND (? IS NULL OR run_id=?) AND execution_status='RECONCILING' AND cancellation_status='NONE' ORDER BY updated_at LIMIT 1",
                (worker_id, target_run_id, target_run_id),
            ).fetchone()
            if reconciling:
                return {"status": "RECONCILING", "run_id": reconciling["run_id"]}

            target_run_id = args.get("run_id")
            candidate = self.conn.execute(
                """SELECT r.* FROM worker_runs r
                WHERE r.worker_id=? AND r.execution_status IN ('PENDING','READY','WAITING_CODEX') AND r.cancellation_status='NONE'
                AND (? IS NULL OR r.run_id=?)
                AND NOT EXISTS (
                    SELECT 1 FROM leases l WHERE l.run_id=r.run_id AND l.attempt_no=r.current_attempt
                    AND l.released_at IS NULL AND l.expires_at>?
                )
                AND NOT EXISTS (
                    SELECT 1 FROM decision_requests d WHERE d.run_id=r.run_id AND d.attempt_no=r.current_attempt AND d.status='PENDING'
                )
                ORDER BY r.created_at LIMIT 1""",
                (worker_id, target_run_id, target_run_id, now),
            ).fetchone()
            if not candidate:
                busy = self.conn.execute(
                    """SELECT r.run_id FROM worker_runs r JOIN leases l ON l.run_id=r.run_id AND l.attempt_no=r.current_attempt
                    WHERE r.worker_id=? AND r.cancellation_status='NONE'
                    AND (? IS NULL OR r.run_id=?)
                    AND l.released_at IS NULL AND l.expires_at>?""",
                    (worker_id, target_run_id, target_run_id, now),
                ).fetchone()
                return {"status": "BUSY" if busy else "NO_TASK"}

            run_id = candidate["run_id"]
            attempt_no = candidate["current_attempt"]
            attempt = self.conn.execute(
                "SELECT * FROM attempts WHERE run_id=? AND attempt_no=?",
                (run_id, attempt_no),
            ).fetchone()
            if not attempt:
                raise ProtocolError("NO_ATTEMPT_DIR", "orchestration has not provisioned the current attempt directory")

            previous = self.conn.execute(
                "SELECT generation FROM leases WHERE run_id=? AND attempt_no=?",
                (run_id, attempt_no),
            ).fetchone()
            generation = int(previous["generation"] if previous else 0) + 1
            token = self._token(run_id, attempt_no, claim_request_id)
            expires = self._expiry()
            ts = _now()
            self.conn.execute(
                """INSERT OR REPLACE INTO leases
                (run_id,attempt_no,generation,owner_token_hash,claim_request_id,worker_instance_id,expires_at,last_progress_at,released_at)
                VALUES(?,?,?,?,?,?,?,?,NULL)""",
                (run_id, attempt_no, generation, token, claim_request_id, args.get("worker_instance_id"), expires, ts),
            )
            self.conn.execute(
                "UPDATE worker_runs SET execution_status='RUNNING',current_attempt=?,updated_at=? WHERE run_id=?",
                (attempt_no, ts, run_id),
            )
            self.conn.execute(
                "UPDATE attempts SET status='RUNNING',started_at=COALESCE(started_at,?) WHERE run_id=? AND attempt_no=?",
                (ts, run_id, attempt_no),
            )
            lease = self.conn.execute(
                "SELECT * FROM leases WHERE run_id=? AND attempt_no=?",
                (run_id, attempt_no),
            ).fetchone()
            _append_event(self.conn, candidate["task_group_id"], run_id, attempt_no, generation, "ATTEMPT_CLAIMED", {
                "attempt_no": attempt_no,
                "generation": generation,
                "worker_instance_id": args.get("worker_instance_id"),
            })
            return self._claim_response(run_id, attempt_no, lease, token)

    def _validate_fencing(self, args: dict[str, Any]) -> sqlite3.Row:
        run_id = args.get("run_id")
        attempt_no = args.get("attempt_no")
        generation = args.get("generation")
        owner_token = args.get("owner_token")
        if not run_id or attempt_no is None or generation is None or not owner_token:
            raise ProtocolError("FENCE_MISSING", "run_id, attempt_no, generation and owner_token are required")

        run = self.conn.execute("SELECT * FROM worker_runs WHERE run_id=?", (run_id,)).fetchone()
        if not run or run["worker_id"] != self.worker_id:
            raise ProtocolError("FENCE_REJECTED", "run does not belong to this Worker")
        if run["cancellation_status"] != "NONE":
            raise ProtocolError("CANCELLED_REJECTED", "cancellation is requested or confirmed")
        if run["execution_status"] in ("SUBMITTED", "FAILED", "CANCELLED"):
            raise ProtocolError("TERMINAL_REJECTED", "run is terminal")
        if int(run["current_attempt"]) != int(attempt_no):
            raise ProtocolError("FENCE_REJECTED", "attempt is not current")

        lease = self.conn.execute(
            "SELECT * FROM leases WHERE run_id=? AND attempt_no=?",
            (run_id, attempt_no),
        ).fetchone()
        if not lease or lease["released_at"]:
            raise ProtocolError("FENCE_REJECTED", "no active lease")
        if int(lease["generation"]) != int(generation):
            raise ProtocolError("FENCE_REJECTED", "generation does not match the current lease")
        if lease["owner_token_hash"] != owner_token:
            raise ProtocolError("FENCE_REJECTED", "owner token does not match the current lease")
        if lease["expires_at"] <= _now():
            raise ProtocolError("FENCE_REJECTED", "lease expired; enter reconciliation")
        return run

    def _fenced_write(self, operation: str, args: dict[str, Any], handler: Callable[[sqlite3.Connection, sqlite3.Row, sqlite3.Row], dict[str, Any]]) -> dict[str, Any]:
        key = args.get("idempotency_key")
        if not key:
            raise ProtocolError("IDEMPOTENCY_REQUIRED", f"{operation} requires idempotency_key")
        with transaction(self.conn):
            cached = self._record_idempotency(operation, key, args)
            if cached is not None:
                return cached
            run = self._validate_fencing(args)
            lease = self.conn.execute(
                "SELECT * FROM leases WHERE run_id=? AND attempt_no=?",
                (args["run_id"], int(args["attempt_no"])),
            ).fetchone()
            result = handler(self.conn, run, lease)
            self._renew(args["run_id"], int(args["attempt_no"]))
            self._store_idempotency(operation, key, args, result)
            return result

    def renew_lease(self, args: dict[str, Any]) -> dict[str, Any]:
        def handler(conn, run, lease):
            expires = self._expiry(args.get("extend_ms"), lease["expires_at"])
            conn.execute(
                "UPDATE leases SET expires_at=?,last_progress_at=? WHERE run_id=? AND attempt_no=?",
                (expires, _now(), run["run_id"], lease["attempt_no"]),
            )
            _append_event(conn, run["task_group_id"], run["run_id"], lease["attempt_no"], lease["generation"], "LEASE_RENEWED", {
                "expires_at": expires,
                "explicit": True,
            })
            return {"lease_expires_at": expires}

        return self._fenced_write("renew_lease", args, handler)

    def checkpoint(self, args: dict[str, Any]) -> dict[str, Any]:
        def handler(conn, run, lease):
            checkpoint = args.get("checkpoint_json") or {}
            conn.execute(
                "UPDATE attempts SET checkpoint_json=? WHERE run_id=? AND attempt_no=?",
                (_canonical(checkpoint), run["run_id"], lease["attempt_no"]),
            )
            _append_event(conn, run["task_group_id"], run["run_id"], lease["attempt_no"], lease["generation"], "CHECKPOINT_SAVED", {})
            return {"status": "saved"}

        return self._fenced_write("checkpoint", args, handler)

    def yield_lease(self, args: dict[str, Any]) -> dict[str, Any]:
        def handler(conn, run, lease):
            next_status = "WAITING_CODEX" if _has_pending_decisions(conn, run["run_id"], lease["attempt_no"]) else "READY"
            ts = _now()
            conn.execute("UPDATE leases SET released_at=? WHERE run_id=? AND attempt_no=?", (ts, run["run_id"], lease["attempt_no"]))
            conn.execute("UPDATE worker_runs SET execution_status=?,updated_at=? WHERE run_id=?", (next_status, ts, run["run_id"]))
            conn.execute("UPDATE attempts SET status=? WHERE run_id=? AND attempt_no=?", (next_status, run["run_id"], lease["attempt_no"]))
            _append_event(conn, run["task_group_id"], run["run_id"], lease["attempt_no"], lease["generation"], "LEASE_YIELDED", {"next_status": next_status})
            return {"status": "released", "next_execution_status": next_status}

        return self._fenced_write("yield", args, handler)

    def report_event(self, args: dict[str, Any]) -> dict[str, Any]:
        def handler(conn, run, lease):
            seq = _append_event(
                conn,
                run["task_group_id"],
                run["run_id"],
                lease["attempt_no"],
                lease["generation"],
                args.get("type") or "progress",
                args.get("payload") or {},
            )
            return {"seq": seq}

        return self._fenced_write("report_event", args, handler)

    def request_decision(self, args: dict[str, Any]) -> dict[str, Any]:
        def handler(conn, run, lease):
            kind = args.get("kind") or "QUESTION"
            if kind not in ("QUESTION", "APPROVAL"):
                raise ProtocolError("INVALID_KIND", "decision kind must be QUESTION or APPROVAL")
            if not args.get("question"):
                raise ProtocolError("QUESTION_REQUIRED", "request_decision requires question")
            decision_id = _new_id("decision")
            context = args.get("context") or {}
            action = args.get("action") or {}
            input_hash = args.get("input_hash") or _sha256_text(_canonical({
                "kind": kind,
                "question": args["question"],
                "context": context,
                "action": action,
            }))
            ts = _now()
            conn.execute(
                """INSERT INTO decision_requests
                (decision_id,task_group_id,run_id,attempt_no,claim_generation,kind,question,context_json,action_json,input_hash,idempotency_key,status,answer_version,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,'PENDING',0,?)""",
                (decision_id, run["task_group_id"], run["run_id"], lease["attempt_no"], lease["generation"], kind, args["question"], _canonical(context), _canonical(action), input_hash, args["idempotency_key"], ts),
            )
            conn.execute("UPDATE worker_runs SET execution_status='WAITING_CODEX',updated_at=? WHERE run_id=?", (ts, run["run_id"]))
            conn.execute("UPDATE attempts SET status='WAITING_CODEX' WHERE run_id=? AND attempt_no=?", (run["run_id"], lease["attempt_no"]))
            _append_event(conn, run["task_group_id"], run["run_id"], lease["attempt_no"], lease["generation"], "DECISION_REQUESTED", {"decision_id": decision_id, "kind": kind})
            return {"decision_id": decision_id}

        return self._fenced_write("request_decision", args, handler)

    def publish_artifact(self, args: dict[str, Any]) -> dict[str, Any]:
        def handler(conn, run, lease):
            name = args.get("name")
            path = args.get("path")
            if not name or not path:
                raise ProtocolError("INVALID_ARTIFACT", "name and path are required")
            attempt = conn.execute("SELECT artifact_dir FROM attempts WHERE run_id=? AND attempt_no=?", (run["run_id"], lease["attempt_no"])).fetchone()
            if not attempt:
                raise ProtocolError("ATTEMPT_NOT_FOUND")
            resolved = os.path.realpath(path)
            if not _contains_path(resolved, attempt["artifact_dir"]):
                raise ProtocolError("PATH_ESCAPE", "artifact must be inside the current attempt artifact_dir")
            if not os.path.isfile(resolved):
                raise ProtocolError("ARTIFACT_MISSING", f"artifact file is missing: {name}")
            actual_hash = _sha256_file(resolved)
            declared = args.get("sha256")
            if declared and declared.lower() != actual_hash:
                raise ProtocolError("HASH_MISMATCH", "declared sha256 does not match the file")
            existing = conn.execute(
                "SELECT artifact_id,sha256 FROM artifacts WHERE run_id=? AND attempt_no=? AND name=?",
                (run["run_id"], lease["attempt_no"], name),
            ).fetchone()
            if existing:
                if existing["sha256"].lower() != actual_hash:
                    raise ProtocolError("ARTIFACT_CONFLICT", "same attempt and artifact name already has different content")
                return {"artifact_id": existing["artifact_id"], "sha256": existing["sha256"]}
            artifact_id = _new_id("artifact")
            conn.execute(
                "INSERT INTO artifacts(artifact_id,run_id,attempt_no,name,path,sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                (artifact_id, run["run_id"], lease["attempt_no"], name, resolved, actual_hash, _now()),
            )
            _append_event(conn, run["task_group_id"], run["run_id"], lease["attempt_no"], lease["generation"], "ARTIFACT_PUBLISHED", {"artifact_id": artifact_id, "name": name})
            return {"artifact_id": artifact_id, "sha256": actual_hash}

        return self._fenced_write("publish_artifact", args, handler)

    def report_failure(self, args: dict[str, Any]) -> dict[str, Any]:
        def handler(conn, run, lease):
            reason = args.get("reason") or "worker cannot continue"
            error_code = args.get("error_code") or "WORKER_FAILURE"
            details = args.get("details") or {}
            ts = _now()
            conn.execute(
                "UPDATE worker_runs SET execution_status='RECONCILING',updated_at=? WHERE run_id=?",
                (ts, run["run_id"]),
            )
            conn.execute(
                "UPDATE attempts SET status='FAILED',terminal_at=? WHERE run_id=? AND attempt_no=?",
                (ts, run["run_id"], lease["attempt_no"]),
            )
            conn.execute(
                "UPDATE leases SET released_at=? WHERE run_id=? AND attempt_no=?",
                (ts, run["run_id"], lease["attempt_no"]),
            )
            _append_event(
                conn,
                run["task_group_id"],
                run["run_id"],
                lease["attempt_no"],
                lease["generation"],
                "WORKER_FAILURE_REPORTED",
                {"reason": reason, "error_code": error_code, "details": details},
            )
            return {"status": "RECONCILING", "attempt_no": lease["attempt_no"]}

        return self._fenced_write("report_failure", args, handler)

    def submit_result(self, args: dict[str, Any]) -> dict[str, Any]:
        def handler(conn, run, lease):
            attempt = conn.execute(
                "SELECT artifact_dir,worktree_dir FROM attempts WHERE run_id=? AND attempt_no=?",
                (run["run_id"], lease["attempt_no"]),
            ).fetchone()
            if not attempt:
                raise ProtocolError("ATTEMPT_NOT_FOUND")
            artifacts = []
            for artifact in args.get("artifacts") or []:
                path = artifact.get("path")
                name = artifact.get("name") or Path(path or "artifact").name
                if not path:
                    raise ProtocolError("ARTIFACT_PATH_REQUIRED", f"artifact {name} requires path")
                resolved = os.path.realpath(path)
                if not _contains_path(resolved, attempt["artifact_dir"]):
                    raise ProtocolError("PATH_ESCAPE", f"artifact {name} is outside the attempt directory")
                if not os.path.isfile(resolved):
                    raise ProtocolError("ARTIFACT_MISSING", f"artifact file is missing: {name}")
                actual_hash = _sha256_file(resolved)
                declared = artifact.get("sha256")
                if declared and declared.lower() != actual_hash:
                    raise ProtocolError("HASH_MISMATCH", f"declared sha256 mismatch for artifact {name}")
                published = conn.execute(
                    "SELECT sha256 FROM artifacts WHERE run_id=? AND attempt_no=? AND name=?",
                    (run["run_id"], lease["attempt_no"], name),
                ).fetchone()
                if published and published["sha256"].lower() != actual_hash:
                    raise ProtocolError("ARTIFACT_CONFLICT", f"artifact {name} differs from the published content")
                artifacts.append({"name": name, "path": resolved, "sha256": actual_hash})

            manifest = {
                "run_id": run["run_id"],
                "attempt_no": lease["attempt_no"],
                "changed_files": args.get("changed_files") or [],
                "untracked_files": args.get("untracked_files") or [],
                "worker_tests": args.get("worker_tests") or [],
                "artifacts": artifacts,
            }
            manifest_json = _canonical(manifest)
            manifest_hash = _sha256_text(manifest_json)
            ts = _now()
            conn.execute(
                "INSERT OR REPLACE INTO result_manifests(run_id,attempt_no,manifest_hash,manifest_json,submitted_at) VALUES(?,?,?,?,?)",
                (run["run_id"], lease["attempt_no"], manifest_hash, manifest_json, ts),
            )
            conn.execute(
                "UPDATE attempts SET status='SUBMITTED',submitted_at=?,terminal_at=?,manifest_hash=? WHERE run_id=? AND attempt_no=?",
                (ts, ts, manifest_hash, run["run_id"], lease["attempt_no"]),
            )
            conn.execute("UPDATE worker_runs SET execution_status='SUBMITTED',updated_at=? WHERE run_id=?", (ts, run["run_id"]))
            conn.execute("UPDATE leases SET released_at=? WHERE run_id=? AND attempt_no=?", (ts, run["run_id"], lease["attempt_no"]))
            _append_event(conn, run["task_group_id"], run["run_id"], lease["attempt_no"], lease["generation"], "RESULT_SUBMITTED", {"manifest_hash": manifest_hash})
            return {"manifest_hash": manifest_hash}

        return self._fenced_write("submit_result", args, handler)


def create_worker_core(conn: sqlite3.Connection, worker_id: str = WORKER_ID) -> WorkerCore:
    return WorkerCore(conn, worker_id=worker_id)
