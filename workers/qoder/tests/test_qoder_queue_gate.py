import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools" / "qoder_queue_gate.py"
MARKER = "[QODER-WORKER-AUTOMATION]"

sys.path.insert(0, str(ROOT))

from qoder_worker_mcp.core import open_worker_db


class QueueGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.db_path = self.root / "state.db"
        conn = open_worker_db(self.db_path, bootstrap=True)
        conn.close()
        self.log_path = self.root / "queue-gate.jsonl"
        self.run_count = 0

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _invoke(self, input_text: str, *, db_path: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["ORCHESTRATION_DB"] = str(db_path or self.db_path)
        env["QODER_QUEUE_GATE_LOG"] = str(self.log_path)
        return subprocess.run(
            [sys.executable, str(SCRIPT)],
            input=input_text,
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
        )

    def _run_gate(self, prompt: str, *, db_path: Path | None = None) -> subprocess.CompletedProcess[str]:
        return self._invoke(json.dumps({
            "hook_event_name": "UserPromptSubmit",
            "session_id": "session-probe",
            "cwd": str(ROOT),
            "prompt": prompt,
        }), db_path=db_path)

    def test_empty_queue_stops_marked_automation_before_model_dispatch(self) -> None:
        result = self._run_gate(f"{MARKER}\nPoll the Qoder worker queue.")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        output = json.loads(result.stdout)
        self.assertIs(output["continue"], False)
        self.assertEqual(output["stopReason"], "NO_TASK")
        self.assertIs(output["suppressOutput"], True)

    def _assert_no_task(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(result.returncode, 0)
        output = json.loads(result.stdout)
        self.assertIs(output["continue"], False)
        self.assertEqual(output["stopReason"], "NO_TASK")

    def _seed_run(
        self,
        *,
        status: str = "PENDING",
        cancellation_status: str = "NONE",
        worker_id: str = "qoder",
    ) -> str:
        self.run_count += 1
        run_id = f"run-{self.run_count}"
        timestamp = "2026-11-29T00:00:00Z"
        conn = open_worker_db(self.db_path)
        try:
            conn.execute(
                """INSERT INTO task_groups(task_group_id,dispatch_id,title,task,base_repository,base_commit,acceptance_spec,status,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (f"tg-{run_id}", f"dispatch-{run_id}", "probe", "probe", str(self.root), "abc", "probe", "ACTIVE", timestamp, timestamp),
            )
            conn.execute(
                """INSERT INTO worker_runs(run_id,task_group_id,worker_id,current_attempt,execution_status,verification_status,cancellation_status,created_at,updated_at)
                VALUES(?,?,?,1,?,'NOT_STARTED',?,?,?)""",
                (run_id, f"tg-{run_id}", worker_id, status, cancellation_status, timestamp, timestamp),
            )
            conn.execute(
                "INSERT INTO attempts(run_id,attempt_no,worktree_dir,artifact_dir,status,checkpoint_json) VALUES(?,1,?,?,'PENDING','{}')",
                (run_id, str(self.root / run_id / "worktree"), str(self.root / run_id / "artifact")),
            )
            conn.commit()
        finally:
            conn.close()
        return run_id

    def _add_lease(self, run_id: str, *, expires_at: str, released_at: str | None = None) -> None:
        conn = open_worker_db(self.db_path)
        try:
            conn.execute(
                """INSERT INTO leases(run_id,attempt_no,generation,owner_token_hash,claim_request_id,worker_instance_id,expires_at,last_progress_at,released_at)
                VALUES(?,1,1,'hash-not-used-by-gate',?, 'probe',?,?,?)""",
                (run_id, f"claim-{run_id}", expires_at, expires_at, released_at),
            )
            conn.commit()
        finally:
            conn.close()

    def _add_decision(self, run_id: str, status: str) -> None:
        conn = open_worker_db(self.db_path)
        try:
            conn.execute(
                """INSERT INTO decision_requests(decision_id,task_group_id,run_id,attempt_no,claim_generation,kind,question,context_json,action_json,input_hash,idempotency_key,status,answer_version,created_at)
                VALUES(?,?,?,1,1,'QUESTION','probe','{}','{}','hash',?,?,0,'2026-11-29T00:00:00Z')""",
                (f"decision-{run_id}-{status}", f"tg-{run_id}", run_id, f"decision-key-{run_id}-{status}", status),
            )
            conn.commit()
        finally:
            conn.close()

    def _log_entries(self) -> list[dict]:
        return [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines()]

    def test_claimable_run_is_allowed_logged_and_database_is_unchanged(self) -> None:
        run_id = self._seed_run()
        before = hashlib.sha256(self.db_path.read_bytes()).hexdigest()

        result = self._run_gate(f"{MARKER}\nPoll the Qoder worker queue.")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "{}\n")
        self.assertEqual(hashlib.sha256(self.db_path.read_bytes()).hexdigest(), before)
        self.assertTrue(self.log_path.is_file(), "allowed automation prompts must write a diagnostic entry")
        entries = self._log_entries()
        self.assertEqual(entries[0]["decision"], "ALLOW")
        self.assertEqual(entries[0]["run_id"], run_id)

    def test_diagnostic_log_records_decision_without_prompt_or_token(self) -> None:
        prompt = f"{MARKER}\nsecret prompt contents"
        result = self._run_gate(prompt)

        self._assert_no_task(result)
        self.assertTrue(self.log_path.is_file(), "marked automation prompts must write a diagnostic entry")
        entries = [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["decision"], "NO_TASK")
        self.assertNotIn("secret prompt contents", self.log_path.read_text(encoding="utf-8"))
        self.assertNotIn("owner_token", entries[0])

    def test_unrelated_or_embedded_marker_prompt_does_not_query_missing_database(self) -> None:
        missing = self.root / "missing" / "state.db"
        for prompt in ("Answer a normal user question.", f"Explain this token: {MARKER}"):
            with self.subTest(prompt=prompt):
                result = self._run_gate(prompt, db_path=missing)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "{}\n")
        self.assertFalse(missing.exists())
        self.assertFalse(self.log_path.exists())

    def test_non_qoder_run_does_not_wake_qoder(self) -> None:
        self._seed_run(worker_id="zcode")

        result = self._run_gate(f"{MARKER}\nPoll.")

        self._assert_no_task(result)

    def test_active_lease_blocks_duplicate_model_turn(self) -> None:
        run_id = self._seed_run(status="RUNNING")
        self._add_lease(run_id, expires_at="2099-01-01T00:00:00Z")

        result = self._run_gate(f"{MARKER}\nPoll.")

        self._assert_no_task(result)
        self.assertEqual(self._log_entries()[0]["decision"], "NO_TASK")

    def test_pending_codex_decision_blocks_until_answered(self) -> None:
        run_id = self._seed_run(status="WAITING_CODEX")
        self._add_decision(run_id, "PENDING")

        result = self._run_gate(f"{MARKER}\nPoll.")

        self._assert_no_task(result)

    def test_answered_codex_decision_allows_resume(self) -> None:
        run_id = self._seed_run(status="WAITING_CODEX")
        self._add_decision(run_id, "ANSWERED")

        result = self._run_gate(f"{MARKER}\nPoll.")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(self._log_entries()[0]["run_id"], run_id)

    def test_reconciling_or_cancelled_run_is_blocked(self) -> None:
        for status, cancellation in (("RECONCILING", "NONE"), ("READY", "REQUESTED")):
            with self.subTest(status=status, cancellation=cancellation):
                self._seed_run(status=status, cancellation_status=cancellation)
                result = self._run_gate(f"{MARKER}\nPoll.")
                self._assert_no_task(result)

    def test_released_lease_allows_the_next_attempt_turn(self) -> None:
        run_id = self._seed_run(status="READY")
        self._add_lease(run_id, expires_at="2099-01-01T00:00:00Z", released_at="2026-11-29T00:00:00Z")

        result = self._run_gate(f"{MARKER}\nPoll.")

        self.assertEqual(result.returncode, 0)

    def test_expired_unreleased_ready_lease_is_blocked_for_reconciliation(self) -> None:
        run_id = self._seed_run(status="READY")
        self._add_lease(run_id, expires_at="2000-01-01T00:00:00Z")

        result = self._run_gate(f"{MARKER}\nPoll.")

        self._assert_no_task(result)

    def test_missing_database_fails_open_without_creating_it(self) -> None:
        missing = self.root / "missing" / "state.db"

        result = self._run_gate(f"{MARKER}\nPoll.", db_path=missing)

        self.assertEqual(result.returncode, 1)
        self.assertIn("QUEUE_PREFLIGHT_ERROR", result.stderr)
        self.assertFalse(missing.exists())
        self.assertTrue(self.log_path.is_file(), "preflight failures must write a diagnostic entry")
        self.assertEqual(self._log_entries()[0]["decision"], "ERROR")

    def test_incompatible_schema_fails_open_and_logs_error(self) -> None:
        conn = open_worker_db(self.db_path)
        try:
            conn.execute("UPDATE schema_meta SET value='99' WHERE key='schema_version'")
            conn.commit()
        finally:
            conn.close()

        result = self._run_gate(f"{MARKER}\nPoll.")

        self.assertEqual(result.returncode, 1)
        self.assertTrue(self.log_path.is_file(), "preflight failures must write a diagnostic entry")
        self.assertEqual(self._log_entries()[0]["decision"], "ERROR")

    def test_malformed_or_non_object_hook_input_fails_open(self) -> None:
        for raw in ("not-json", "[]"):
            with self.subTest(raw=raw):
                result = self._invoke(raw)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "{}\n")


if __name__ == "__main__":
    unittest.main()
