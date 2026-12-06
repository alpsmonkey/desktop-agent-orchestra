"""Orchestration MCP core: transactional protocol operations."""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .db import (
    DEFAULT_LEASE_TTL_MS,
    PROTOCOL_VERSION,
    SCHEMA_VERSION,
    _new_id,
    _utc_now,
    connect,
    ensure_server_secret,
    get_meta_int,
    migrate,
)


class ProtocolError(Exception):
    def __init__(self, code: str, message: str = "", recovery: dict[str, Any] | None = None):
        self.code = code
        self.message = message or code
        self.recovery = recovery
        super().__init__(self.message)


LEASE_TTL_S = DEFAULT_LEASE_TTL_MS // 1000
QUESTION_TTL_S = 900


def _hash_owner_token(run_id: str, attempt_no: int, claim_request_id: str, secret: str) -> str:
    return hashlib.sha256(f"{run_id}:{attempt_no}:{claim_request_id}:{secret}".encode()).hexdigest()


def _hash_input(content: Any) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)


def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row else None


def _has_pending_decisions(conn: sqlite3.Connection, run_id: str, attempt_no: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM decision_requests WHERE run_id=? AND attempt_no=? AND status='PENDING' LIMIT 1",
        (run_id, attempt_no),
    ).fetchone() is not None


def _record_idempotency(
    conn: sqlite3.Connection,
    actor: str,
    operation: str,
    key: str,
    content_hash: str,
) -> dict[str, Any] | None:
    existing = conn.execute(
        "SELECT result_json FROM idempotency_records WHERE actor=? AND operation=? AND idempotency_key=?",
        (actor, operation, key),
    ).fetchone()
    if existing:
        result = json.loads(existing["result_json"])
        stored = result.get("_content_hash")
        if stored and stored != content_hash:
            raise ProtocolError("IDEMPOTENCY_CONFLICT")
        return result
    return None


def _store_idempotency(
    conn: sqlite3.Connection,
    actor: str,
    operation: str,
    key: str,
    result: dict[str, Any],
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO idempotency_records(actor,operation,idempotency_key,result_json,created_at) VALUES(?,?,?,?,?)",
        (actor, operation, key, _json(result), _utc_now()),
    )


def _append_event(
    conn: sqlite3.Connection,
    task_group_id: str,
    run_id: str | None,
    attempt_no: int | None,
    generation: int | None,
    event_type: str,
    payload: dict[str, Any] | None = None,
) -> int:
    cursor = conn.execute(
        "INSERT INTO events(task_group_id,run_id,attempt_no,generation,type,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
        (task_group_id, run_id, attempt_no, generation, event_type, _json(payload or {}), _utc_now()),
    )
    return int(cursor.lastrowid)


def _prepare_attempt_dir(directory: str | Path) -> str:
    try:
        attempt_path = Path(directory).expanduser().resolve()
        attempt_path.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError, RuntimeError) as exc:
        raise ProtocolError("MISSING_ATTEMPT_DIR", f"cannot prepare attempt directory {directory}: {exc}") from None
    return str(attempt_path)


class OrchestrationEngine:
    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or None
        self.conn = connect(self.db_path)
        try:
            migrate(self.conn)
            self.secret = ensure_server_secret(self.conn)
            self.lease_ttl_ms = get_meta_int(self.conn, "lease_ttl_ms", DEFAULT_LEASE_TTL_MS)
        except Exception:
            self.conn.close()
            raise

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------
    # Codex orchestration tools
    # ------------------------------------------------------------------

    def dispatch_group(
        self,
        dispatch_id: str,
        worker_ids: list[str],
        title: str,
        task: str,
        base_repository: str,
        base_commit: str,
        acceptance_spec: str,
        attempt_dirs: dict[str, str],
        hard_deadline_at: str | None = None,
        queue_deadline_at: str | None = None,
    ) -> dict[str, Any]:
        content_hash = _hash_input(
            {
                "worker_ids": sorted(worker_ids),
                "title": title,
                "task": task,
                "base_repository": base_repository,
                "base_commit": base_commit,
                "acceptance_spec": acceptance_spec,
                "attempt_dirs": attempt_dirs,
            }
        )
        cached = _record_idempotency(self.conn, "codex", "dispatch_group", dispatch_id, content_hash)
        if cached:
            return cached
        for worker_id in worker_ids:
            if not attempt_dirs.get(worker_id, "").strip():
                raise ProtocolError("MISSING_ATTEMPT_DIR", f"attempt_dirs missing worker_id={worker_id}")
        prepared_dirs = {worker_id: _prepare_attempt_dir(attempt_dirs[worker_id]) for worker_id in worker_ids}
        now = _utc_now()
        task_group_id = _new_id("group")
        run_ids = []
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            self.conn.execute(
                """INSERT INTO task_groups
                (task_group_id,dispatch_id,title,task,base_repository,base_commit,acceptance_spec,status,hard_deadline_at,queue_deadline_at,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (task_group_id, dispatch_id, title, task, base_repository, base_commit, acceptance_spec, "ACTIVE", hard_deadline_at, queue_deadline_at, now, now),
            )
            for worker_id in worker_ids:
                run_id = _new_id(f"run-{worker_id}")
                run_ids.append(run_id)
                self.conn.execute(
                    """INSERT INTO worker_runs
                    (run_id,task_group_id,worker_id,current_attempt,execution_status,verification_status,cancellation_status,created_at,updated_at)
                    VALUES(?,?,?,1,'PENDING','NOT_STARTED','NONE',?,?)""",
                    (run_id, task_group_id, worker_id, now, now),
                )
                attempt_dir = prepared_dirs[worker_id]
                self.conn.execute(
                    "INSERT INTO attempts(run_id,attempt_no,worktree_dir,artifact_dir,status,checkpoint_json) VALUES(?,1,?,?,'PENDING','{}')",
                    (run_id, attempt_dir, attempt_dir),
                )
            _append_event(self.conn, task_group_id, None, None, None, "GROUP_DISPATCHED", {"run_ids": run_ids})
            result = {"task_group_id": task_group_id, "run_ids": run_ids, "status": "ACTIVE"}
            warnings = []
            if not (":\\" in task or ":/" in task or task.startswith("/")):
                warnings.append("TASK_NO_ABSOLUTE_PATH: task 未包含绝对路径，Worker 可能依赖会话历史")
            if len(acceptance_spec.strip()) < 20:
                warnings.append("ACCEPTANCE_SPEC_TOO_SHORT: 验收标准少于 20 字符")
            if warnings:
                result["warnings"] = warnings
            result["orchestration_db"] = str(self.db_path) if self.db_path else str(self.conn.execute("PRAGMA database_list").fetchall()[0][2])
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "codex", "dispatch_group", dispatch_id, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    def poll_status(
        self,
        task_group_id: str,
        after_seq: int = 0,
        timeout_ms: int = 0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + max(timeout_ms, 0) / 1000.0
        while True:
            self.reconcile_expired_leases()
            events = self.conn.execute(
                "SELECT * FROM events WHERE task_group_id=? AND seq>? ORDER BY seq LIMIT 500",
                (task_group_id, after_seq),
            ).fetchall()
            runs = self.conn.execute(
                "SELECT run_id,worker_id,current_attempt,execution_status,verification_status,cancellation_status FROM worker_runs WHERE task_group_id=?",
                (task_group_id,),
            ).fetchall()
            group = self.conn.execute(
                "SELECT task_group_id,status FROM task_groups WHERE task_group_id=?",
                (task_group_id,),
            ).fetchone()
            if not group:
                raise ProtocolError("GROUP_NOT_FOUND")
            if events or timeout_ms <= 0 or time.monotonic() >= deadline:
                run_list = [_row_dict(run) for run in runs]
                run_ids = [run["run_id"] for run in runs]
                decisions: list[dict[str, Any]] = []
                for run_id in run_ids:
                    rows = self.conn.execute(
                        "SELECT decision_id,run_id,attempt_no,kind,question,context_json,action_json,input_hash,status,answer_version FROM decision_requests WHERE run_id=? AND status IN ('PENDING','ANSWERED') ORDER BY created_at",
                        (run_id,),
                    ).fetchall()
                    decisions.extend(_row_dict(row) for row in rows)
                verification = self.conn.execute(
                    """SELECT vr.* FROM verification_records vr
                    JOIN worker_runs wr ON vr.run_id=wr.run_id
                    WHERE wr.task_group_id=? ORDER BY vr.created_at""",
                    (task_group_id,),
                ).fetchall()
                reconciling = self.conn.execute(
                    "SELECT run_id,current_attempt,execution_status FROM worker_runs WHERE task_group_id=? AND execution_status='RECONCILING' ORDER BY updated_at",
                    (task_group_id,),
                ).fetchall()
                unverifiable = self.conn.execute(
                    "SELECT run_id,current_attempt,execution_status FROM worker_runs WHERE task_group_id=? AND execution_status='UNVERIFIABLE' ORDER BY updated_at",
                    (task_group_id,),
                ).fetchall()
                result = {
                    "task_group_id": task_group_id,
                    "group_status": group["status"],
                    "events": [_row_dict(event) for event in events],
                    "runs": run_list,
                    "decisions": decisions,
                    "verification": [_row_dict(record) for record in verification],
                    "reconciling": [_row_dict(record) for record in reconciling],
                    "unverifiable": [_row_dict(record) for record in unverifiable],
                    "last_seq": events[-1]["seq"] if events else after_seq,
                    "timedOut": bool(events) is False and timeout_ms > 0,
                    "protocol_version": PROTOCOL_VERSION,
                    "schema_version": SCHEMA_VERSION,
                }
                return result
            time.sleep(0.1)

    def answer_decision(self, decision_id: str, answer: str, idempotency_key: str) -> dict[str, Any]:
        content_hash = _hash_input({"decision_id": decision_id, "answer": answer})
        cached = _record_idempotency(self.conn, "codex", "answer_decision", idempotency_key, content_hash)
        if cached:
            return cached
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            decision = self.conn.execute(
                "SELECT * FROM decision_requests WHERE decision_id=?",
                (decision_id,),
            ).fetchone()
            if not decision:
                raise ProtocolError("DECISION_NOT_FOUND")
            if decision["status"] in ("CANCELLED", "EXPIRED"):
                raise ProtocolError("DECISION_CLOSED", f"decision status={decision['status']}")
            version = decision["answer_version"] + 1
            now = _utc_now()
            self.conn.execute(
                "INSERT INTO decision_answers(decision_id,answer_version,answer,actor,idempotency_key,created_at) VALUES(?,?,?,?,?,?)",
                (decision_id, version, answer, "codex", idempotency_key, now),
            )
            self.conn.execute(
                "UPDATE decision_requests SET status='ANSWERED',answer_version=?,answered_at=? WHERE decision_id=?",
                (version, now, decision_id),
            )
            _append_event(
                self.conn,
                decision["task_group_id"],
                decision["run_id"],
                decision["attempt_no"],
                decision["claim_generation"],
                "DECISION_ANSWERED",
                {"decision_id": decision_id, "answer_version": version},
            )
            if decision["status"] == "PENDING" and not _has_pending_decisions(
                self.conn, decision["run_id"], decision["attempt_no"]
            ):
                self.conn.execute(
                    "UPDATE worker_runs SET execution_status='READY',updated_at=? WHERE run_id=? AND execution_status='WAITING_CODEX'",
                    (now, decision["run_id"]),
                )
            result = {"decision_id": decision_id, "answer_version": version}
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "codex", "answer_decision", idempotency_key, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    def cancel_group(self, task_group_id: str, run_id: str | None = None) -> dict[str, Any]:
        now = _utc_now()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            group = self.conn.execute(
                "SELECT status FROM task_groups WHERE task_group_id=?",
                (task_group_id,),
            ).fetchone()
            if not group:
                raise ProtocolError("GROUP_NOT_FOUND")
            if group["status"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
                raise ProtocolError("ALREADY_TERMINAL")
            new_group_status = "CANCELLING"
            self.conn.execute(
                "UPDATE task_groups SET status=?,updated_at=? WHERE task_group_id=?",
                (new_group_status, now, task_group_id),
            )
            runs = self.conn.execute(
                "SELECT run_id,execution_status,cancellation_status FROM worker_runs WHERE task_group_id=?",
                (task_group_id,),
            ).fetchall()
            target_runs = [run for run in runs if run_id is None or run["run_id"] == run_id]
            for run in target_runs:
                if run["cancellation_status"] in ("CONFIRMED", "UNCONFIRMED"):
                    continue
                self.conn.execute(
                    "UPDATE worker_runs SET cancellation_status='REQUESTED',updated_at=? WHERE run_id=?",
                    (now, run["run_id"]),
                )
            _append_event(self.conn, task_group_id, run_id, None, None, "CANCEL_REQUESTED", {"run_id": run_id})
            self.conn.commit()
            return {"cancellation_status": "REQUESTED", "group_status": new_group_status}
        except Exception:
            self.conn.rollback()
            raise

    def coordinate_next(self, coordinator_tick_id: str) -> dict[str, Any]:
        cached = self.conn.execute(
            "SELECT * FROM coordinator_ticks WHERE coordinator_tick_id=?",
            (coordinator_tick_id,),
        ).fetchone()
        if cached:
            return {"status": cached["status"], "already_processed": True}
        self.reconcile_expired_leases()
        now = _utc_now()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self.conn.execute(
                "INSERT OR IGNORE INTO coordinator_ticks(coordinator_tick_id,status,created_at) VALUES(?,'ACTIVE',?)",
                (coordinator_tick_id, now),
            )
            self.conn.execute(
                "DELETE FROM coordinator_leases WHERE expires_at < ?",
                (now,),
            )
            lease_row = self.conn.execute(
                "SELECT owner FROM coordinator_leases WHERE lease_key='codex_coordinator'",
            ).fetchone()
            if lease_row:
                raise ProtocolError("COORDINATOR_BUSY")
            lease_expires = _iso(datetime.now(timezone.utc) + timedelta(seconds=LEASE_TTL_S))
            self.conn.execute(
                "INSERT INTO coordinator_leases(lease_key,owner,expires_at) VALUES('codex_coordinator',?,?)",
                (coordinator_tick_id, lease_expires),
            )
            pending_decisions = self.conn.execute(
                """SELECT dr.* FROM decision_requests dr
                JOIN worker_runs wr ON dr.run_id=wr.run_id
                WHERE dr.status='PENDING' AND wr.cancellation_status='NONE'
                ORDER BY dr.created_at""",
            ).fetchall()
            submitted = self.conn.execute(
                """SELECT wr.run_id,wr.task_group_id,wr.current_attempt,wr.verification_status
                FROM worker_runs wr
                WHERE wr.execution_status='SUBMITTED' AND wr.verification_status='NOT_STARTED' AND wr.cancellation_status='NONE'
                ORDER BY wr.updated_at""",
            ).fetchall()
            reconciling = self.conn.execute(
                "SELECT run_id,current_attempt,execution_status FROM worker_runs WHERE execution_status='RECONCILING' AND cancellation_status='NONE'",
            ).fetchall()
            unverifiable = self.conn.execute(
                "SELECT run_id,current_attempt,execution_status FROM worker_runs WHERE execution_status='UNVERIFIABLE' AND cancellation_status='NONE'",
            ).fetchall()
            retryable = self.conn.execute(
                """SELECT run_id,current_attempt,execution_status FROM worker_runs
                WHERE execution_status='FAILED' AND cancellation_status='NONE'
                AND run_id IN (SELECT run_id FROM reconcile_decisions WHERE decision='new_attempt_retry')
                """,
            ).fetchall()
            self.conn.commit()
            return {
                "coordinator_tick_id": coordinator_tick_id,
                "status": "ACTIVE",
                "pending_decisions": [_row_dict(row) for row in pending_decisions],
                "pending_verifications": [_row_dict(row) for row in submitted],
                "reconciling": [_row_dict(row) for row in reconciling],
                "unverifiable": [_row_dict(row) for row in unverifiable],
                "retryable_failures": [_row_dict(row) for row in retryable],
            }
        except Exception:
            self.conn.rollback()
            raise

    def renew_lease(
        self,
        run_id: str,
        attempt_no: int,
        generation: int,
        owner_token: str,
        idempotency_key: str,
        extend_ms: int = LEASE_TTL_S * 1000,
    ) -> dict[str, Any]:
        content_hash = _hash_input({"run_id": run_id, "attempt_no": attempt_no, "generation": generation, "extend_ms": extend_ms})
        cached = _record_idempotency(self.conn, "worker", "renew_lease", idempotency_key, content_hash)
        if cached:
            return cached
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            lease = self._verify_lease(run_id, attempt_no, generation, owner_token)
            extend_seconds = max(min(extend_ms, self.lease_ttl_ms), 1000) / 1000.0
            current_expiry = _parse_iso(lease["expires_at"])
            base_time = max(current_expiry, datetime.now(timezone.utc))
            expires = _iso(base_time + timedelta(seconds=extend_seconds))
            self.conn.execute(
                "UPDATE leases SET expires_at=?, last_progress_at=? WHERE run_id=? AND attempt_no=?",
                (expires, _utc_now(), run_id, attempt_no),
            )
            _append_event(self.conn, "", run_id, attempt_no, generation, "LEASE_RENEWED", {"expires_at": expires})
            result = {"lease_expires_at": expires}
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "worker", "renew_lease", idempotency_key, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    def submit_verification(
        self,
        run_id: str,
        attempt_no: int,
        verdict: str,
        command: str,
        exit_code: int | None,
        idempotency_key: str,
        environment: str | None = None,
        log_summary: str | None = None,
    ) -> dict[str, Any]:
        content_hash = _hash_input(
            {"run_id": run_id, "attempt_no": attempt_no, "verdict": verdict, "command": command, "exit_code": exit_code}
        )
        cached = _record_idempotency(self.conn, "codex", "submit_verification", idempotency_key, content_hash)
        if cached:
            return cached
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            run = self.conn.execute(
                "SELECT run_id,task_group_id,current_attempt,execution_status,cancellation_status FROM worker_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if not run:
                raise ProtocolError("RUN_NOT_FOUND")
            if run["cancellation_status"] != "NONE":
                raise ProtocolError("CANCELLED_REJECTED")
            group = self.conn.execute(
                "SELECT status FROM task_groups WHERE task_group_id=?",
                (run["task_group_id"],),
            ).fetchone()
            if group["status"] in ("CANCELLING", "CANCELLED", "UNCONFIRMED"):
                raise ProtocolError("CANCELLED_REJECTED")
            manifest = self.conn.execute(
                "SELECT manifest_hash FROM result_manifests WHERE run_id=? AND attempt_no=?",
                (run_id, attempt_no),
            ).fetchone()
            if not manifest:
                raise ProtocolError("NO_SUBMITTED_RESULT")
            verification_id = _new_id("verify")
            now = _utc_now()
            self.conn.execute(
                "INSERT INTO verification_records(verification_id,run_id,attempt_no,verdict,command,exit_code,environment,log_summary,idempotency_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (verification_id, run_id, attempt_no, verdict, command, exit_code, environment, log_summary, idempotency_key, now),
            )
            new_verification_status = "PASSED" if verdict == "PASSED" else "FAILED"
            self.conn.execute(
                "UPDATE worker_runs SET verification_status=?,updated_at=? WHERE run_id=?",
                (new_verification_status, now, run_id),
            )
            group_id = run["task_group_id"]
            remaining = self.conn.execute(
                """SELECT COUNT(*) AS pending FROM worker_runs
                WHERE task_group_id=?
                AND NOT (execution_status='SUBMITTED' AND verification_status='PASSED' AND cancellation_status='NONE')""",
                (group_id,),
            ).fetchone()
            if remaining["pending"] == 0:
                self.conn.execute(
                    "UPDATE task_groups SET status='SUCCEEDED',updated_at=? WHERE task_group_id=?",
                    (now, group_id),
                )
            _append_event(self.conn, group_id, run_id, attempt_no, None, "VERIFICATION_SUBMITTED", {"verdict": verdict})
            result = {"verification_id": verification_id, "verdict": verdict}
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "codex", "submit_verification", idempotency_key, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    def reconcile_run(
        self,
        run_id: str,
        decision: str,
        reason: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        content_hash = _hash_input({"run_id": run_id, "decision": decision, "reason": reason})
        cached = _record_idempotency(self.conn, "codex", "reconcile_run", idempotency_key, content_hash)
        if cached:
            return cached
        if decision not in ("resume_same_attempt", "new_attempt_retry", "mark_failed", "cancel"):
            raise ProtocolError("INVALID_DECISION")
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            run = self.conn.execute(
                "SELECT run_id,task_group_id,current_attempt,execution_status FROM worker_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if not run:
                raise ProtocolError("RUN_NOT_FOUND")
            allowed_decisions = {
                "SUBMITTED": {"cancel"},
                "FAILED": {"new_attempt_retry"},
                "CANCELLED": set(),
            }.get(run["execution_status"], {"resume_same_attempt", "new_attempt_retry", "mark_failed", "cancel"})
            if decision not in allowed_decisions:
                raise ProtocolError(
                    "INVALID_TRANSITION",
                    f"execution_status={run['execution_status']} does not allow decision={decision}",
                )
            now = _utc_now()
            new_attempt = run["current_attempt"]
            new_execution_status = run["execution_status"]
            if decision in ("resume_same_attempt", "new_attempt_retry"):
                self.conn.execute(
                    "UPDATE leases SET released_at=? WHERE run_id=? AND attempt_no=? AND released_at IS NULL",
                    (now, run_id, run["current_attempt"]),
                )
            if decision == "resume_same_attempt":
                new_execution_status = "READY"
                self.conn.execute(
                    "UPDATE worker_runs SET execution_status='READY',updated_at=? WHERE run_id=?",
                    (now, run_id),
                )
            elif decision == "new_attempt_retry":
                new_attempt = run["current_attempt"] + 1
                new_execution_status = "PENDING"
                self.conn.execute(
                    "UPDATE worker_runs SET current_attempt=?,execution_status='PENDING',updated_at=? WHERE run_id=?",
                    (new_attempt, now, run_id),
                )
                attempt_row = self.conn.execute(
                    "SELECT artifact_dir FROM attempts WHERE run_id=? AND attempt_no=?",
                    (run_id, run["current_attempt"]),
                ).fetchone()
                base_artifact = attempt_row["artifact_dir"] if attempt_row else ""
                previous_dir = Path(base_artifact) if base_artifact else Path(f".orchestration/{run_id}/attempt-{run['current_attempt']}")
                previous_suffix = f"attempt-{run['current_attempt']}"
                prefix = previous_dir.name.removesuffix(previous_suffix) if previous_dir.name.endswith(previous_suffix) else f"{previous_dir.name}-"
                new_artifact_dir = _prepare_attempt_dir(previous_dir.with_name(f"{prefix}attempt-{new_attempt}"))
                self.conn.execute(
                    "INSERT INTO attempts(run_id,attempt_no,worktree_dir,artifact_dir,status,checkpoint_json) VALUES(?,?,?,?,'PENDING','{}')",
                    (run_id, new_attempt, new_artifact_dir, new_artifact_dir),
                )
            elif decision == "mark_failed":
                new_execution_status = "FAILED"
                self.conn.execute(
                    "UPDATE worker_runs SET execution_status='FAILED',updated_at=? WHERE run_id=?",
                    (now, run_id),
                )
            elif decision == "cancel":
                self.conn.execute(
                    "UPDATE worker_runs SET cancellation_status='REQUESTED',updated_at=? WHERE run_id=?",
                    (now, run_id),
                )
            self.conn.execute(
                "INSERT INTO reconcile_decisions(reconcile_id,run_id,attempt_no,decision,reason,idempotency_key,created_at) VALUES(?,?,?,?,?,?,?)",
                (_new_id("reconcile"), run_id, new_attempt, decision, reason, idempotency_key, now),
            )
            _append_event(self.conn, run["task_group_id"], run_id, new_attempt, None, "RECONCILE_DECISION", {"decision": decision})
            result = {"run_id": run_id, "attempt_no": new_attempt, "decision": decision, "execution_status": new_execution_status}
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "codex", "reconcile_run", idempotency_key, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    def reconcile_expired_leases(self) -> dict[str, Any]:
        now = _utc_now()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            expired = self.conn.execute(
                """SELECT l.run_id,l.attempt_no,l.generation,wr.task_group_id,wr.execution_status
                FROM leases l
                JOIN worker_runs wr ON wr.run_id=l.run_id
                WHERE l.released_at IS NULL AND l.expires_at<? AND wr.current_attempt=l.attempt_no
                AND wr.execution_status IN ('RUNNING','READY')""",
                (now,),
            ).fetchall()
            unverifiable: list[dict[str, Any]] = []
            for lease in expired:
                self.conn.execute(
                    "UPDATE worker_runs SET execution_status='UNVERIFIABLE',updated_at=? WHERE run_id=?",
                    (now, lease["run_id"]),
                )
                self.conn.execute(
                    "UPDATE attempts SET status='UNVERIFIABLE' WHERE run_id=? AND attempt_no=?",
                    (lease["run_id"], lease["attempt_no"]),
                )
                payload = {
                    "run_id": lease["run_id"],
                    "attempt_no": lease["attempt_no"],
                    "generation": lease["generation"],
                    "previous_execution_status": lease["execution_status"],
                    "unverifiable_since": now,
                }
                _append_event(self.conn, lease["task_group_id"], lease["run_id"], lease["attempt_no"], lease["generation"], "LEASE_EXPIRED", payload)
                unverifiable.append({"run_id": lease["run_id"], **payload})
            self.conn.commit()
            return {"unverifiable_runs": unverifiable, "count": len(unverifiable)}
        except Exception:
            self.conn.rollback()
            raise

    def get_artifacts(self, run_id: str, attempt_no: int | None = None) -> dict[str, Any]:
        if attempt_no is not None:
            rows = self.conn.execute(
                "SELECT artifact_id,name,path,sha256 FROM artifacts WHERE run_id=? AND attempt_no=? ORDER BY created_at",
                (run_id, attempt_no),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT artifact_id,name,path,sha256 FROM artifacts WHERE run_id=? ORDER BY created_at",
                (run_id,),
            ).fetchall()
        return {"run_id": run_id, "artifacts": [_row_dict(row) for row in rows]}

    # ------------------------------------------------------------------
    # Worker MCP operations (shared DB, called by fake Worker tests)
    # ------------------------------------------------------------------

    def _verify_lease(
        self,
        run_id: str,
        attempt_no: int,
        generation: int,
        owner_token: str,
    ) -> sqlite3.Row:
        lease = self.conn.execute(
            "SELECT * FROM leases WHERE run_id=? AND attempt_no=?",
            (run_id, attempt_no),
        ).fetchone()
        if not lease or lease["released_at"]:
            raise ProtocolError(
                "FENCE_REJECTED",
                "no active lease",
                {
                    "command": "claim_or_resume",
                    "context": {"run_id": run_id, "attempt_no": attempt_no, "reason": "no_active_lease"},
                },
            )
        expected_hash = _hash_owner_token(run_id, attempt_no, lease["claim_request_id"] or "", self.secret)
        if (
            lease["generation"] != generation
            or not hmac.compare_digest(lease["owner_token_hash"] or "", expected_hash)
            or not hmac.compare_digest(lease["owner_token_hash"] or "", owner_token)
        ):
            raise ProtocolError(
                "FENCE_REJECTED",
                "generation or token mismatch",
                {
                    "command": "claim_or_resume",
                    "context": {
                        "run_id": run_id,
                        "attempt_no": attempt_no,
                        "reason": "generation_or_token_mismatch",
                    },
                },
            )
        if lease["expires_at"] < _utc_now():
            raise ProtocolError(
                "FENCE_REJECTED",
                "lease expired",
                {
                    "command": "claim_or_resume",
                    "context": {"run_id": run_id, "attempt_no": attempt_no, "reason": "lease_expired"},
                },
            )
        return lease

    def _renew_lease_on_success(self, run_id: str, attempt_no: int) -> None:
        ttl_seconds = self.lease_ttl_ms / 1000.0
        lease = self.conn.execute(
            "SELECT expires_at FROM leases WHERE run_id=? AND attempt_no=?",
            (run_id, attempt_no),
        ).fetchone()
        if not lease:
            return
        current_expiry = _parse_iso(lease["expires_at"])
        base_time = max(current_expiry, datetime.now(timezone.utc))
        expires = _iso(base_time + timedelta(seconds=ttl_seconds))
        self.conn.execute(
            "UPDATE leases SET expires_at=?, last_progress_at=? WHERE run_id=? AND attempt_no=?",
            (expires, _utc_now(), run_id, attempt_no),
        )

    def _check_cancellation(self, run_id: str) -> sqlite3.Row:
        run = self.conn.execute(
            "SELECT run_id,task_group_id,current_attempt,execution_status,cancellation_status FROM worker_runs WHERE run_id=?",
            (run_id,),
        ).fetchone
        if not run:
            raise ProtocolError("RUN_NOT_FOUND")
        if run["cancellation_status"] != "NONE":
            raise ProtocolError("CANCELLED_REJECTED")
        return run

    def claim_or_resume(self, worker_id: str, claim_request_id: str, worker_instance_id: str | None = None) -> dict[str, Any]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            existing = self.conn.execute(
                "SELECT run_id,attempt_no FROM leases WHERE claim_request_id=?",
                (claim_request_id,),
            ).fetchone()
            if existing:
                run_id, attempt_no = existing["run_id"], existing["attempt_no"]
                lease = self.conn.execute(
                    "SELECT * FROM leases WHERE run_id=? AND attempt_no=?",
                    (run_id, attempt_no),
                ).fetchone()
                run = self.conn.execute(
                    "SELECT * FROM worker_runs WHERE run_id=?",
                    (run_id,),
                ).fetchone()
                token = _hash_owner_token(run_id, attempt_no, claim_request_id, self.secret)
                if lease["owner_token_hash"] == token:
                    self.conn.commit()
                    return self._claim_response(run_id, attempt_no, run, lease, token)
            runs = self.conn.execute(
                "SELECT * FROM worker_runs WHERE worker_id=? AND execution_status IN ('PENDING','READY','WAITING_CODEX','UNVERIFIABLE') AND cancellation_status='NONE' ORDER BY created_at LIMIT 1",
                (worker_id,),
            )
            run = runs.fetchone()
            if not run:
                self.conn.commit()
                return {"status": "NO_TASK"}
            run_id = run["run_id"]
            attempt_no = run["current_attempt"]
            if run["execution_status"] == "WAITING_CODEX":
                if _has_pending_decisions(self.conn, run_id, attempt_no):
                    self.conn.commit()
                    return {"status": "NO_TASK"}
                self.conn.execute(
                    "UPDATE worker_runs SET execution_status='READY',updated_at=? WHERE run_id=?",
                    (_utc_now(), run_id),
                )
            attempt = self.conn.execute(
                "SELECT status FROM attempts WHERE run_id=? AND attempt_no=?",
                (run_id, attempt_no),
            ).fetchone()
            if attempt and attempt["status"] == "RECONCILING":
                self.conn.commit()
                return {"status": "RECONCILING", "run_id": run_id}
            lease = self.conn.execute(
                "SELECT * FROM leases WHERE run_id=? AND attempt_no=?",
                (run_id, attempt_no),
            ).fetchone()
            if lease and not lease["released_at"] and lease["expires_at"] > _utc_now():
                self.conn.commit()
                return {"status": "BUSY", "run_id": run_id}
            generation = (lease["generation"] + 1) if lease else 1
            token_plain = f"{run_id}:{attempt_no}:{claim_request_id}:{self.secret}"
            token_hash = hashlib.sha256(token_plain.encode()).hexdigest()
            expires = _iso(datetime.now(timezone.utc) + timedelta(seconds=LEASE_TTL_S))
            now = _utc_now()
            self.conn.execute(
                """INSERT OR REPLACE INTO leases
                (run_id,attempt_no,generation,owner_token_hash,claim_request_id,worker_instance_id,expires_at,last_progress_at,released_at)
                VALUES(?,?,?,?,?,?,?,?,NULL)""",
                (run_id, attempt_no, generation, token_hash, claim_request_id, worker_instance_id, expires, now),
            )
            self.conn.execute(
                "UPDATE worker_runs SET execution_status='RUNNING',updated_at=? WHERE run_id=?",
                (now, run_id),
            )
            self.conn.execute(
                "UPDATE attempts SET status='RUNNING',started_at=COALESCE(started_at,?) WHERE run_id=? AND attempt_no=?",
                (now, run_id, attempt_no),
            )
            group_id = run["task_group_id"]
            _append_event(self.conn, group_id, run_id, attempt_no, generation, "ATTEMPT_CLAIMED", {"worker_instance_id": worker_instance_id})
            token = token_hash
            fresh_run = self.conn.execute("SELECT * FROM worker_runs WHERE run_id=?", (run_id,)).fetchone()
            self.conn.commit()
            return self._claim_response(run_id, attempt_no, fresh_run, self.conn.execute("SELECT * FROM leases WHERE run_id=? AND attempt_no=?", (run_id, attempt_no)).fetchone(), token)
        except Exception:
            self.conn.rollback()
            raise

    def _claim_response(self, run_id: str, attempt_no: int, run: sqlite3.Row, lease: sqlite3.Row, owner_token: str) -> dict[str, Any]:
        group = self.conn.execute(
            "SELECT task,base_repository,base_commit,acceptance_spec FROM task_groups WHERE task_group_id=?",
            (run["task_group_id"],),
        ).fetchone()
        attempt_row = self.conn.execute(
            "SELECT worktree_dir,artifact_dir FROM attempts WHERE run_id=? AND attempt_no=?",
            (run_id, attempt_no),
        ).fetchone()
        checkpoint_row = self.conn.execute(
            "SELECT checkpoint_json FROM attempts WHERE run_id=? AND attempt_no=?",
            (run_id, attempt_no),
        ).fetchone()
        decisions = self.conn.execute(
            "SELECT decision_id,kind,status,question,answer_version,context_json FROM decision_requests WHERE run_id=? AND attempt_no=? AND status IN ('PENDING','ANSWERED') ORDER BY created_at",
            (run_id, attempt_no),
        ).fetchall()
        answer_rows = self.conn.execute(
            "SELECT decision_id,answer_version,answer FROM decision_answers WHERE decision_id IN (?)",
            (",".join(d["decision_id"] for d in decisions),) if decisions else ("__none__",),
        ).fetchall()
        answers_by_id = {row["decision_id"]: row["answer"] for row in answer_rows}
        pending = []
        for decision in decisions:
            entry = dict(decision)
            if decision["status"] == "ANSWERED":
                entry["answer"] = answers_by_id.get(decision["decision_id"], "")
            pending.append(entry)
        return {
            "run_id": run_id,
            "attempt_no": attempt_no,
            "generation": lease["generation"],
            "owner_token": owner_token,
            "lease_expires_at": lease["expires_at"],
            "execution_status": run["execution_status"],
            "task": group["task"],
            "base_commit": group["base_commit"],
            "acceptance_spec": group["acceptance_spec"],
            "worktree": attempt_row["worktree_dir"],
            "checkpoint": json.loads(checkpoint_row["checkpoint_json"]),
            "pending_decisions": pending,
            "context_policy": "IGNORE_SESSION_HISTORY_AND_MEMORY: 本响应的 task/acceptance_spec/checkpoint/pending_decisions 是本轮唯一事实源",
        }

    def checkpoint(self, run_id: str, attempt_no: int, generation: int, owner_token: str, idempotency_key: str, checkpoint_json: dict[str, Any]) -> dict[str, Any]:
        content_hash = _hash_input(checkpoint_json)
        cached = _record_idempotency(self.conn, "worker", "checkpoint", idempotency_key, content_hash)
        if cached:
            return cached
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self._verify_lease(run_id, attempt_no, generation, owner_token)
            self._renew_lease_on_success(run_id, attempt_no)
            run = self.conn.execute(
                "SELECT task_group_id FROM worker_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            self.conn.execute(
                "UPDATE attempts SET checkpoint_json=? WHERE run_id=? AND attempt_no=?",
                (_json(checkpoint_json), run_id, attempt_no),
            )
            _append_event(self.conn, run["task_group_id"], run_id, attempt_no, generation, "CHECKPOINT_SAVED", {})
            result = {"status": "ok"}
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "worker", "checkpoint", idempotency_key, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    def yield_lease(self, run_id: str, attempt_no: int, generation: int, owner_token: str, idempotency_key: str) -> dict[str, Any]:
        content_hash = _hash_input({"run_id": run_id, "attempt_no": attempt_no, "generation": generation})
        cached = _record_idempotency(self.conn, "worker", "yield", idempotency_key, content_hash)
        if cached:
            return cached
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self._verify_lease(run_id, attempt_no, generation, owner_token)
            now = _utc_now()
            self.conn.execute(
                "UPDATE leases SET released_at=? WHERE run_id=? AND attempt_no=?",
                (now, run_id, attempt_no),
            )
            run = self.conn.execute(
                "SELECT task_group_id FROM worker_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            next_status = (
                "WAITING_CODEX"
                if _has_pending_decisions(self.conn, run_id, attempt_no)
                else "READY"
            )
            self.conn.execute(
                "UPDATE worker_runs SET execution_status=?,updated_at=? WHERE run_id=?",
                (next_status, now, run_id),
            )
            _append_event(self.conn, run["task_group_id"], run_id, attempt_no, generation, "LEASE_YIELDED", {})
            result = {"status": "released"}
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "worker", "yield", idempotency_key, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    def report_event(self, run_id: str, attempt_no: int, generation: int, owner_token: str, idempotency_key: str, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        content_hash = _hash_input({"type": event_type, "payload": payload})
        cached = _record_idempotency(self.conn, "worker", "report_event", idempotency_key, content_hash)
        if cached:
            return cached
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self._verify_lease(run_id, attempt_no, generation, owner_token)
            self._renew_lease_on_success(run_id, attempt_no)
            run = self.conn.execute(
                "SELECT task_group_id FROM worker_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            seq = _append_event(self.conn, run["task_group_id"], run_id, attempt_no, generation, event_type, payload)
            self.conn.execute(
                "UPDATE leases SET last_progress_at=? WHERE run_id=? AND attempt_no=?",
                (_utc_now(), run_id, attempt_no),
            )
            result = {"seq": seq}
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "worker", "report_event", idempotency_key, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    def request_decision(self, run_id: str, attempt_no: int, generation: int, owner_token: str, idempotency_key: str, kind: str, question: str, context: dict[str, Any] | None = None, action: dict[str, Any] | None = None, input_hash: str | None = None) -> dict[str, Any]:
        content_hash = _hash_input({"kind": kind, "question": question, "context": context, "action": action, "input_hash": input_hash})
        cached = _record_idempotency(self.conn, "worker", "request_decision", idempotency_key, content_hash)
        if cached:
            return cached
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            lease = self._verify_lease(run_id, attempt_no, generation, owner_token)
            self._renew_lease_on_success(run_id, attempt_no)
            run = self.conn.execute(
                "SELECT task_group_id,execution_status,cancellation_status FROM worker_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if run["execution_status"] in ("SUBMITTED", "FAILED", "CANCELLED"):
                raise ProtocolError("TERMINAL_REJECTED", recovery={"command": None})
            if kind not in ("QUESTION", "APPROVAL"):
                raise ProtocolError("INVALID_KIND", "kind must be QUESTION or APPROVAL")
            resolved_input_hash = input_hash or _hash_input({"question": question, "context": context, "action": action})
            decision_id = _new_id("decision")
            now = _utc_now()
            self.conn.execute(
                """INSERT INTO decision_requests
                (decision_id,task_group_id,run_id,attempt_no,claim_generation,kind,question,context_json,action_json,input_hash,idempotency_key,status,answer_version,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,'PENDING',0,?)""",
                (decision_id, run["task_group_id"], run_id, attempt_no, generation, kind, question, _json(context or {}), _json(action or {}), resolved_input_hash, idempotency_key, now),
            )
            if run["execution_status"] == "RUNNING":
                self.conn.execute(
                    "UPDATE worker_runs SET execution_status='WAITING_CODEX',updated_at=? WHERE run_id=?",
                    (now, run_id),
                )
            _append_event(self.conn, run["task_group_id"], run_id, attempt_no, generation, "DECISION_REQUESTED", {"decision_id": decision_id, "kind": kind})
            result = {"decision_id": decision_id}
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "worker", "request_decision", idempotency_key, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    def publish_artifact(self, run_id: str, attempt_no: int, generation: int, owner_token: str, idempotency_key: str, name: str, path: str, sha256: str) -> dict[str, Any]:
        content_hash = _hash_input({"name": name, "path": path, "sha256": sha256})
        cached = _record_idempotency(self.conn, "worker", "publish_artifact", idempotency_key, content_hash)
        if cached:
            return cached
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self._verify_lease(run_id, attempt_no, generation, owner_token)
            self._renew_lease_on_success(run_id, attempt_no)
            attempt = self.conn.execute(
                "SELECT artifact_dir FROM attempts WHERE run_id=? AND attempt_no=?",
            (run_id, attempt_no),
            ).fetchone()
            if not attempt:
                raise ProtocolError("ATTEMPT_NOT_FOUND")
            resolved = Path(path).resolve()
            allowed = Path(attempt["artifact_dir"]).resolve()
            try:
                resolved.relative_to(allowed)
            except ValueError:
                raise ProtocolError("PATH_ESCAPED", f"path={path} outside attempt dir")
            if not resolved.is_file():
                raise ProtocolError("ARTIFACT_NOT_FOUND", f"artifact file does not exist: {path}")
            actual_hash = _sha256_file(resolved)
            if actual_hash.lower() != sha256.lower():
                raise ProtocolError(
                    "HASH_MISMATCH",
                    f"declared sha256={sha256} but actual file hash={actual_hash}",
                )
            run = self.conn.execute(
                "SELECT task_group_id FROM worker_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            artifact_id = _new_id("artifact")
            now = _utc_now()
            self.conn.execute(
                "INSERT OR IGNORE INTO artifacts(artifact_id,run_id,attempt_no,name,path,sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                (artifact_id, run_id, attempt_no, name, str(resolved), sha256, now),
            )
            settled = self.conn.execute(
                "SELECT artifact_id,sha256 FROM artifacts WHERE run_id=? AND attempt_no=? AND name=?",
                (run_id, attempt_no, name),
            ).fetchone()
            if not settled or settled["sha256"].lower() != sha256.lower():
                raise ProtocolError(
                    "SETTLEMENT_VERIFY_FAILED",
                    "artifact post-write readback mismatch",
                    {
                        "command": "resubmit_with_same_idempotency_key",
                        "context": {
                            "idempotency_key": idempotency_key,
                            "run_id": run_id,
                            "attempt_no": attempt_no,
                            "name": name,
                        },
                    },
                )
            _append_event(self.conn, run["task_group_id"], run_id, attempt_no, generation, "ARTIFACT_PUBLISHED", {"name": name})
            result = {"artifact_id": artifact_id}
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "worker", "publish_artifact", idempotency_key, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    def report_failure(
        self,
        run_id: str,
        attempt_no: int,
        generation: int,
        owner_token: str,
        idempotency_key: str,
        reason: str,
        error_code: str = "WORKER_FAILURE",
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        content_hash = _hash_input({"reason": reason, "error_code": error_code, "details": details})
        cached = _record_idempotency(self.conn, "worker", "report_failure", idempotency_key, content_hash)
        if cached:
            return cached
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self._verify_lease(run_id, attempt_no, generation, owner_token)
            run = self.conn.execute(
                "SELECT task_group_id,execution_status,cancellation_status FROM worker_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if run["execution_status"] in ("SUBMITTED", "FAILED", "CANCELLED"):
                raise ProtocolError("TERMINAL_REJECTED", recovery={"command": None})
            if run["cancellation_status"] != "NONE":
                raise ProtocolError("CANCELLED_REJECTED")
            now = _utc_now()
            self.conn.execute(
                "UPDATE worker_runs SET execution_status='RECONCILING',updated_at=? WHERE run_id=?",
                (now, run_id),
            )
            self.conn.execute(
                "UPDATE attempts SET status='FAILED',terminal_at=? WHERE run_id=? AND attempt_no=?",
                (now, run_id, attempt_no),
            )
            self.conn.execute(
                "UPDATE leases SET released_at=? WHERE run_id=? AND attempt_no=?",
                (now, run_id, attempt_no),
            )
            payload = {
                "reason": reason,
                "error_code": error_code,
                "details": details or {},
            }
            _append_event(self.conn, run["task_group_id"], run_id, attempt_no, generation, "WORKER_FAILURE_REPORTED", payload)
            result = {"status": "RECONCILING", "attempt_no": attempt_no}
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "worker", "report_failure", idempotency_key, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    def submit_result(self, run_id: str, attempt_no: int, generation: int, owner_token: str, idempotency_key: str, changed_files: list[str], untracked_files: list[str], worker_tests: list[dict[str, Any]], artifacts: list[dict[str, Any]]) -> dict[str, Any]:
        content_hash = _hash_input({"changed_files": changed_files, "untracked_files": untracked_files, "worker_tests": worker_tests, "artifacts": artifacts})
        cached = _record_idempotency(self.conn, "worker", "submit_result", idempotency_key, content_hash)
        if cached:
            return cached
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self._verify_lease(run_id, attempt_no, generation, owner_token)
            self._renew_lease_on_success(run_id, attempt_no)
            run = self.conn.execute(
                "SELECT task_group_id,execution_status,cancellation_status FROM worker_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if run["execution_status"] in ("SUBMITTED", "FAILED", "CANCELLED"):
                raise ProtocolError("TERMINAL_REJECTED", recovery={"command": None})
            if run["cancellation_status"] != "NONE":
                raise ProtocolError("CANCELLED_REJECTED")
            attempt = self.conn.execute(
                "SELECT artifact_dir,worktree_dir FROM attempts WHERE run_id=? AND attempt_no=?",
                (run_id, attempt_no),
            ).fetchone()
            if not attempt:
                raise ProtocolError("ATTEMPT_NOT_FOUND")
            manifest = {
                "run_id": run_id,
                "attempt_no": attempt_no,
                "changed_files": changed_files,
                "untracked_files": untracked_files,
                "worker_tests": worker_tests,
                "artifacts": artifacts,
            }
            manifest_hash = _hash_input(manifest)
            now = _utc_now()
            self.conn.execute(
                "INSERT OR REPLACE INTO result_manifests(run_id,attempt_no,manifest_hash,manifest_json,submitted_at) VALUES(?,?,?,?,?)",
                (run_id, attempt_no, manifest_hash, _json(manifest), now),
            )
            self.conn.execute(
                "UPDATE attempts SET status='SUBMITTED',submitted_at=?,manifest_hash=? WHERE run_id=? AND attempt_no=?",
                (now, manifest_hash, run_id, attempt_no),
            )
            self.conn.execute(
                "UPDATE worker_runs SET execution_status='SUBMITTED',updated_at=? WHERE run_id=?",
                (now, run_id),
            )
            self.conn.execute(
                "UPDATE leases SET released_at=? WHERE run_id=? AND attempt_no=?",
                (now, run_id, attempt_no),
            )
            settled_manifest = self.conn.execute(
                "SELECT manifest_hash FROM result_manifests WHERE run_id=? AND attempt_no=?",
                (run_id, attempt_no),
            ).fetchone()
            settled_run = self.conn.execute(
                "SELECT execution_status FROM worker_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            settled_attempt = self.conn.execute(
                "SELECT status FROM attempts WHERE run_id=? AND attempt_no=?",
                (run_id, attempt_no),
            ).fetchone()
            if (
                not settled_manifest
                or settled_manifest["manifest_hash"] != manifest_hash
                or not settled_run
                or settled_run["execution_status"] != "SUBMITTED"
                or not settled_attempt
                or settled_attempt["status"] != "SUBMITTED"
            ):
                raise ProtocolError(
                    "SETTLEMENT_VERIFY_FAILED",
                    "submit post-write readback mismatch",
                    {
                        "command": "resubmit_with_same_idempotency_key",
                        "context": {
                            "idempotency_key": idempotency_key,
                            "run_id": run_id,
                            "attempt_no": attempt_no,
                        },
                    },
                )
            _append_event(self.conn, run["task_group_id"], run_id, attempt_no, generation, "RESULT_SUBMITTED", {"manifest_hash": manifest_hash})
            result = {"manifest_hash": manifest_hash}
            result["_content_hash"] = content_hash
            _store_idempotency(self.conn, "worker", "submit_result", idempotency_key, result)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise
