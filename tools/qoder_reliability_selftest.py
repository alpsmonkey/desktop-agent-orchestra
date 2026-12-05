"""Run R1-R7 Worker reliability checks against the authoritative SQLite database."""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from orchestration_mcp.core import OrchestrationEngine, ProtocolError  # noqa: E402
from qoder_worker_mcp.core import WORKER_ID, ProtocolError as WorkerProtocolError, create_worker_core, open_worker_db  # noqa: E402


@dataclass
class Result:
    scenario: str
    passed: bool
    expected: str
    actual: str
    evidence: dict[str, Any]


def new_core(worker_id: str = WORKER_ID):
    conn = open_worker_db()
    return conn, create_worker_core(conn, worker_id=worker_id)


def claim(core, label: str, worker_id: str = WORKER_ID):
    return core.claim_or_resume({
        "worker_id": worker_id,
        "claim_request_id": label,
        "worker_instance_id": label,
    })


def write_args(claim_result, key):
    return {
        "run_id": claim_result["run_id"],
        "attempt_no": claim_result["attempt_no"],
        "generation": claim_result["generation"],
        "owner_token": claim_result["owner_token"],
        "idempotency_key": key,
    }


def release_quietly(core, claim_result, key: str) -> None:
    try:
        core.yield_lease(write_args(claim_result, key))
    except (ProtocolError, WorkerProtocolError):
        pass


def dispatch(engine: OrchestrationEngine, dispatch_id: str, attempt_root: Path, worker_id: str = WORKER_ID):
    attempt_dir = attempt_root / dispatch_id
    attempt_dir.mkdir(parents=True, exist_ok=True)
    return engine.dispatch_group(
        dispatch_id=dispatch_id,
        worker_ids=[worker_id],
        title=f"Qoder reliability {dispatch_id}",
        task="Create probe.txt containing qoder in the assigned attempt directory.",
        base_repository=str(attempt_root),
        base_commit="reliability-selftest",
        acceptance_spec="probe.txt exists inside the assigned attempt directory",
        attempt_dirs={worker_id: str(attempt_dir)},
    )


def run() -> list[Result]:
    results: list[Result] = []
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    attempt_root = ROOT / "probe" / "qoder" / "reliability-runs"
    engine = OrchestrationEngine()
    db_path = Path(engine.conn.execute("PRAGMA database_list").fetchone()[2])

    # R1 two independent connections
    worker_id = f"qoder-r1-{stamp}"
    group = dispatch(engine, f"qoder-reliability-r1-{stamp}", attempt_root, worker_id)
    run_id = group["run_ids"][0]
    conn_a, core_a = new_core(worker_id)
    conn_b, core_b = new_core(worker_id)
    first = claim(core_a, f"r1-claim-a-{stamp}", worker_id)
    second = claim(core_b, f"r1-claim-b-{stamp}", worker_id)
    lease = conn_a.execute(
        "SELECT generation,worker_instance_id FROM leases WHERE run_id=?",
        (run_id,),
    ).fetchone()
    results.append(Result("R1", second.get("status") == "BUSY" and first.get("run_id") == run_id,
                          "one lease owner; second BUSY", f"a=RUNNING b={second.get('status')}",
                          {"lease": dict(lease), "db": str(db_path), "run_id": run_id}))
    release_quietly(core_a, first, f"r1-cleanup-{stamp}")
    conn_a.close(); conn_b.close()

    # R2 response loss
    worker_id = f"qoder-r2-{stamp}"
    group = dispatch(engine, f"qoder-reliability-r2-{stamp}", attempt_root, worker_id)
    run_id = group["run_ids"][0]
    conn, core = new_core(worker_id)
    original = claim(core, f"r2-loss-{stamp}", worker_id)
    recovered = claim(core, f"r2-loss-{stamp}", worker_id)
    results.append(Result("R2", original["generation"] == recovered["generation"] and original["owner_token"] == recovered["owner_token"],
                          "same claim_request_id recovers same generation/token",
                          f"generation={original['generation']}",
                          {"run_id": run_id, "token_hash": original["owner_token"][:12]})
)
    release_quietly(core, original, f"r2-cleanup-{stamp}")
    conn.close()

    # R3 stale generation
    worker_id = f"qoder-r3-{stamp}"
    group = dispatch(engine, f"qoder-reliability-r3-{stamp}", attempt_root, worker_id)
    run_id = group["run_ids"][0]
    conn, core = new_core(worker_id)
    old = claim(core, f"r3-old-{stamp}", worker_id)
    core.yield_lease(write_args(old, "r3-yield"))
    new = claim(core, f"r3-new-{stamp}", worker_id)
    try:
        core.checkpoint({**write_args(old, "r3-old-write"), "checkpoint_json": {"stale": True}})
        code = "ACCEPTED"
    except (ProtocolError, WorkerProtocolError) as exc:
        code = exc.code
    results.append(Result("R3", code == "FENCE_REJECTED" and new["generation"] == old["generation"] + 1,
                          "old generation FENCE_REJECTED", code,
                          {"run_id": run_id, "old_generation": old["generation"], "new_generation": new["generation"]}))
    release_quietly(core, new, f"r3-cleanup-{stamp}")
    conn.close()

    # R4 lease expiry -> RECONCILING and no retry
    worker_id = f"qoder-r4-{stamp}"
    group = dispatch(engine, f"qoder-reliability-r4-{stamp}", attempt_root, worker_id)
    run_id = group["run_ids"][0]
    conn_a, core_a = new_core(worker_id)
    claim(core_a, f"r4-owner-{stamp}", worker_id)
    conn_a.execute(
        "UPDATE leases SET expires_at='2000-01-01T00:00:00.000Z' WHERE run_id=?",
        (run_id,),
    )
    conn_a.commit()
    conn_b, core_b = new_core(worker_id)
    outcome = claim(core_b, f"r4-resume-{stamp}", worker_id)
    stored = conn_a.execute("SELECT execution_status FROM worker_runs WHERE run_id=?", (run_id,)).fetchone()
    event = conn_a.execute(
        "SELECT seq,payload_json FROM events WHERE run_id=? AND type='LEASE_EXPIRED' ORDER BY seq DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    results.append(Result("R4", outcome.get("status") == "RECONCILING" and stored["execution_status"] == "RECONCILING" and event is not None,
                          "expired owner claim returns RECONCILING; no Worker retry", outcome.get("status"),
                          {"run_id": run_id, "lease_expired_event": dict(event) if event else None}))
    engine.reconcile_run(run_id, "mark_failed", "qoder R4 selftest cleanup after observing RECONCILING", f"r4-cleanup-{stamp}")
    conn_a.close(); conn_b.close()

    # R5 cancellation rejects late submit
    worker_id = f"qoder-r5-{stamp}"
    group = dispatch(engine, f"qoder-reliability-r5-{stamp}", attempt_root, worker_id)
    run_id = group["run_ids"][0]
    conn, core = new_core(worker_id)
    owner = claim(core, f"r5-owner-{stamp}", worker_id)
    engine.cancel_group(group["task_group_id"], run_id=run_id)
    try:
        core.submit_result({**write_args(owner, "r5-late-submit"), "changed_files": [], "untracked_files": [], "worker_tests": [], "artifacts": []})
        code = "ACCEPTED"
    except (ProtocolError, WorkerProtocolError) as exc:
        code = exc.code
    final = conn.execute("SELECT execution_status,cancellation_status FROM worker_runs WHERE run_id=?", (run_id,)).fetchone()
    results.append(Result("R5", code == "CANCELLED_REJECTED" and final["execution_status"] != "SUBMITTED",
                          "late submit rejected after cancellation", code,
                          {"run_id": run_id, "worker_run": dict(final)}))
    engine.reconcile_run(run_id, "mark_failed", "qoder R5 selftest cleanup after observing cancellation rejection", f"r5-cleanup-{stamp}")
    conn.close()

    # R6 decision and result idempotency replay
    worker_id = f"qoder-r6-{stamp}"
    group = dispatch(engine, f"qoder-reliability-r6-{stamp}", attempt_root, worker_id)
    run_id = group["run_ids"][0]
    conn, core = new_core(worker_id)
    owner = claim(core, f"r6-owner-{stamp}", worker_id)
    decision_args = {**write_args(owner, "r6-question-loss"), "kind": "QUESTION", "question": "Is qoder probe.txt acceptable?"}
    decision = core.request_decision(decision_args)
    replayed = core.request_decision(decision_args)
    decision_events = conn.execute(
        "SELECT COUNT(*) FROM events WHERE run_id=? AND type='DECISION_REQUESTED'",
        (run_id,),
    ).fetchone()[0]
    submit_args = {
        **write_args(owner, "r6-submit-loss"),
        "changed_files": ["probe.txt"],
        "untracked_files": [],
        "worker_tests": [],
        "artifacts": [],
    }
    submitted = core.submit_result(submit_args)
    replay_submit = core.submit_result(submit_args)
    manifest_rows = conn.execute(
        "SELECT COUNT(*) FROM result_manifests WHERE run_id=?",
        (run_id,),
    ).fetchone()[0]
    results.append(Result("R6", decision["decision_id"] == replayed["decision_id"] and decision_events == 1
                          and submitted["manifest_hash"] == replay_submit["manifest_hash"] and manifest_rows == 1,
                          "same idempotency key replays original ids/hashes",
                          f"decision={decision['decision_id']}; manifests={manifest_rows}",
                          {"run_id": run_id, "manifest_hash": submitted["manifest_hash"]}))
    conn.close()

    # R7 ten implicit renewals without fencing
    worker_id = f"qoder-r7-{stamp}"
    group = dispatch(engine, f"qoder-reliability-r7-{stamp}", attempt_root, worker_id)
    run_id = group["run_ids"][0]
    conn, core = new_core(worker_id)
    owner = claim(core, f"r7-owner-{stamp}", worker_id)
    before = conn.execute("SELECT expires_at FROM leases WHERE run_id=?", (run_id,)).fetchone()["expires_at"]
    errors = []
    for index in range(10):
        try:
            core.checkpoint({**write_args(owner, f"r7-checkpoint-{index}"), "checkpoint_json": {"index": index}})
        except (ProtocolError, WorkerProtocolError) as exc:
            errors.append({"index": index, "code": exc.code})
    after = conn.execute("SELECT expires_at,released_at FROM leases WHERE run_id=?", (run_id,)).fetchone()
    results.append(Result("R7", not errors and after["released_at"] is None and after["expires_at"] > before,
                          "10 successful writes refresh expiry and never fence",
                          f"errors={len(errors)}; expires={before} -> {after['expires_at']}",
                          {"run_id": run_id, "errors": errors}))
    release_quietly(core, owner, f"r7-cleanup-{stamp}")
    conn.close()

    engine.close()
    return results


if __name__ == "__main__":
    payload = [asdict(result) for result in run()]
    print(json.dumps({"passed": all(r["passed"] for r in payload), "results": payload}, ensure_ascii=False, indent=2))
    raise SystemExit(0 if all(r["passed"] for r in payload) else 1)
