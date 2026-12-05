"""Orchestration status watcher.

Polls the authoritative state.db every 60 seconds and records status
changes for task groups, runs, and pending decisions. When a change is
detected, the watcher updates watcher-status.json and appends an event to
watcher-events.log so the user (or Codex) can pick it up.
"""

import json
import sqlite3
import os
import time
from datetime import datetime, timezone
from pathlib import Path


def _orchestration_home() -> Path:
    home = os.environ.get("ORCHESTRATION_HOME")
    if home:
        return Path(home).expanduser()
    return Path.home() / ".orchestration"

DB_PATH = Path(os.environ.get("ORCHESTRATION_DB") or _orchestration_home() / "state.db")
STATUS_PATH = _orchestration_home() / "watcher-status.json"
EVENTS_PATH = _orchestration_home() / "watcher-events.log"
POLL_INTERVAL_SECONDS = 60
SESSION_RUN_THRESHOLD = 3


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_state() -> dict:
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        groups = conn.execute(
            "SELECT task_group_id, dispatch_id, status FROM task_groups ORDER BY created_at"
        ).fetchall()
        runs = conn.execute(
            "SELECT run_id, task_group_id, worker_id, execution_status, verification_status, cancellation_status FROM worker_runs"
        ).fetchall()
        decisions = conn.execute(
            "SELECT decision_id, run_id, status FROM decision_requests WHERE status='PENDING'"
        ).fetchall()
        return {
            "groups": {row["task_group_id"]: row["status"] for row in groups},
            "runs": {
                row["run_id"]: {
                    "group": row["task_group_id"],
                    "worker": row["worker_id"],
                    "execution": row["execution_status"],
                    "verification": row["verification_status"],
                    "cancellation": row["cancellation_status"],
                }
                for row in runs
            },
            "pending_decisions": [dict(row) for row in decisions],
        }
    finally:
        conn.close()


def diff_state(previous: dict | None, current: dict) -> list[str]:
    changes: list[str] = []
    if previous is None:
        changes.append("watcher initialized")
        return changes
    prev_groups = previous.get("groups", {})
    for group_id, status in current.get("groups", {}).items():
        before = prev_groups.get(group_id)
        if before is None:
            changes.append(f"group {group_id} dispatched (status {status})")
        elif before != status:
            changes.append(f"group {group_id} status: {before} -> {status}")
    prev_runs = previous.get("runs", {})
    for run_id, run in current.get("runs", {}).items():
        prev = prev_runs.get(run_id)
        if prev and (prev.get("execution") != run["execution"] or prev.get("verification") != run["verification"]):
            changes.append(
                f"run {run_id} [{run['worker']}]: exec {prev.get('execution')}->{run['execution']}, verify {prev.get('verification')}->{run['verification']}"
            )
    prev_decisions = {d["decision_id"] for d in previous.get("pending_decisions", [])}
    for decision in current.get("pending_decisions", []):
        if decision["decision_id"] not in prev_decisions:
            changes.append(f"PENDING decision awaiting Codex: {decision['decision_id']} (run {decision['run_id']})")
    return changes


def session_load_warnings(
    current: dict,
    previous: dict | None,
    counted_runs: dict[str, set],
    alerted: set[str],
) -> list[str]:
    """Warn when one worker picks up many distinct runs while the watcher runs.

    Only runs that are new or that just left PENDING are counted. The first
    poll is a baseline: everything already in state.db is ignored, so a
    long-lived database cannot raise a false SESSION_LOAD alarm on startup.
    """
    warnings: list[str] = []
    prev_runs = previous.get("runs", {}) if previous else {}
    for run_id, run in current.get("runs", {}).items():
        if run["execution"] == "PENDING":
            continue
        worker = run["worker"]
        counted_runs.setdefault(worker, set())
        if previous is None:
            continue
        prev = prev_runs.get(run_id)
        if prev is None or prev.get("execution") == "PENDING":
            counted_runs[worker].add(run_id)
    for worker, runs in counted_runs.items():
        if len(runs) >= SESSION_RUN_THRESHOLD and worker not in alerted:
            alerted.add(worker)
            warnings.append(
                f"SESSION_LOAD: worker {worker} has picked up {len(runs)} distinct runs since watcher start; consider rebuilding its session"
            )
    return warnings


def poll_once(previous: dict | None, counted_runs: dict, alerted: set[str]) -> dict:
    current = read_state()
    changes = diff_state(previous, current)
    changes += session_load_warnings(current, previous, counted_runs, alerted)
    snapshot = {
        "updated_at": utc_now(),
        "groups": current.get("groups", {}),
        "pending_decisions": current.get("pending_decisions", []),
        "runs_since_start": {worker: len(runs) for worker, runs in counted_runs.items()},
    }
    STATUS_PATH.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
    if changes:
        with EVENTS_PATH.open("a", encoding="utf-8") as handle:
            for change in changes:
                handle.write(f"[{utc_now()}] {change}\n")
    return current


def main() -> None:
    previous: dict | None = None
    counted_runs: dict = {}
    alerted: set[str] = set()
    while True:
        try:
            previous = poll_once(previous, counted_runs, alerted)
        except Exception as exc:  # keep watcher alive; record error
            with EVENTS_PATH.open("a", encoding="utf-8") as handle:
                handle.write(f"[{utc_now()}] watcher error: {exc}\n")
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
