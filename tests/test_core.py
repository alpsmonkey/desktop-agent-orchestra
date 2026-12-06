import json
import tempfile
import unittest
from pathlib import Path

from orchestration_mcp.core import OrchestrationEngine, ProtocolError
from orchestration_mcp.db import _utc_now


class OrchestrationCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._temp.name) / "state.db"
        self.engine = OrchestrationEngine(self.db_path)
        self.attempt_dirs = {
            "zcode": str(Path(self._temp.name) / "zcode"),
            "qoder": str(Path(self._temp.name) / "qoder"),
        }

    def tearDown(self) -> None:
        self.engine.close()
        self._temp.cleanup()

    def _dispatch(self, worker_ids: list[str] | None = None, attempt_dirs: dict[str, str] | None = None) -> dict:
        worker_ids = worker_ids or ["zcode"]
        dirs = attempt_dirs if attempt_dirs is not None else {worker_id: str(Path(self._temp.name) / worker_id) for worker_id in worker_ids}
        return self.engine.dispatch_group(
            dispatch_id="dispatch-001",
            worker_ids=worker_ids,
            title="test group",
            task="implement function",
            base_repository="/tmp/repo",
            base_commit="abc123",
            acceptance_spec="pytest passes",
            attempt_dirs=dirs,
        )

    def test_dispatch_rejects_a_file_used_as_attempt_directory(self) -> None:
        blocked_path = Path(self.attempt_dirs["zcode"])
        blocked_path.write_text("existing file", encoding="utf-8")
        with self.assertRaises(ProtocolError) as context:
            self._dispatch(attempt_dirs={"zcode": str(blocked_path)})
        self.assertEqual(context.exception.code, "MISSING_ATTEMPT_DIR")
        self.assertEqual(self.engine.conn.execute("SELECT COUNT(*) FROM worker_runs").fetchone()[0], 0)
        self.assertEqual(blocked_path.read_text(encoding="utf-8"), "existing file")

    def test_dispatch_and_claim_and_submit(self) -> None:
        dispatched = self._dispatch()
        run_id = dispatched["run_ids"][0]
        self.assertTrue(Path(self.attempt_dirs["zcode"]).is_dir())
        claimed = self.engine.claim_or_resume("zcode", "claim-001", "instance-a")
        self.assertEqual(claimed["run_id"], run_id)
        self.assertEqual(claimed["attempt_no"], 1)
        self.assertIn("owner_token", claimed)
        self.engine.checkpoint(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
            "checkpoint-001", {"completed_steps": ["step1"], "next_step": "step2"},
        )
        self.engine.yield_lease(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"], "yield-001",
        )
        resumed = self.engine.claim_or_resume("zcode", "claim-002", "instance-b")
        self.assertEqual(resumed["run_id"], run_id)
        self.assertEqual(resumed["checkpoint"]["completed_steps"], ["step1"])
        self.engine.submit_result(
            resumed["run_id"], resumed["attempt_no"], resumed["generation"], resumed["owner_token"], "submit-001",
            changed_files=["src/a.py"], untracked_files=[], worker_tests=[], artifacts=[],
        )
        status = self.engine.poll_status(dispatched["task_group_id"])
        run = status["runs"][0]
        self.assertEqual(run["execution_status"], "SUBMITTED")

    def test_dispatch_idempotency(self) -> None:
        first = self._dispatch()
        second = self._dispatch()
        self.assertEqual(first["task_group_id"], second["task_group_id"])
        self.assertEqual(first["run_ids"], second["run_ids"])

    def test_claim_response_loss_recovers_same_authorization(self) -> None:
        self._dispatch()
        first = self.engine.claim_or_resume("zcode", "claim-lost", "instance-a")
        recovered = self.engine.claim_or_resume("zcode", "claim-lost", "instance-a")
        self.assertEqual(first["owner_token"], recovered["owner_token"])
        self.assertEqual(first["generation"], recovered["generation"])

    def test_old_generation_rejected(self) -> None:
        self._dispatch()
        first = self.engine.claim_or_resume("zcode", "claim-old", "instance-a")
        self.engine.yield_lease(
            first["run_id"], first["attempt_no"], first["generation"], first["owner_token"], "yield-old",
        )
        second = self.engine.claim_or_resume("zcode", "claim-new", "instance-b")
        self.assertNotEqual(first["generation"], second["generation"])
        with self.assertRaises(ProtocolError) as context:
            self.engine.checkpoint(
                second["run_id"], second["attempt_no"], first["generation"], first["owner_token"],
                "checkpoint-stale", {"stale": True},
            )
        self.assertEqual(context.exception.code, "FENCE_REJECTED")

    def test_wrong_owner_token_is_rejected(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-token", "instance-a")
        with self.assertRaises(ProtocolError) as context:
            self.engine.checkpoint(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"], "wrong-token",
                "checkpoint-wrong-token", {"stale": True},
            )
        self.assertEqual(context.exception.code, "FENCE_REJECTED")

    def test_decision_flow_preserves_answer_across_generations(self) -> None:
        dispatched = self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-question", "instance-a")
        decision = self.engine.request_decision(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
            "question-001", "QUESTION", "Use SQLite or file queue?",
        )
        self.engine.yield_lease(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"], "yield-question",
        )
        status = self.engine.poll_status(dispatched["task_group_id"])
        self.assertTrue(status["decisions"])
        answered = self.engine.answer_decision(decision["decision_id"], "Use SQLite", "answer-001")
        self.assertEqual(answered["answer_version"], 1)
        resumed = self.engine.claim_or_resume("zcode", "claim-resume-after-answer", "instance-b")
        self.assertEqual(resumed["pending_decisions"][0]["answer"], "Use SQLite")

    def test_pending_decision_blocks_reclaim_until_answered(self) -> None:
        dispatched = self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-waiting", "instance-a")
        decision = self.engine.request_decision(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
            "question-waiting", "QUESTION", "Need Codex answer",
        )
        self.engine.yield_lease(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"], "yield-waiting",
        )
        status = self.engine.poll_status(dispatched["task_group_id"])
        self.assertEqual(status["runs"][0]["execution_status"], "WAITING_CODEX")
        blocked = self.engine.claim_or_resume("zcode", "claim-blocked", "instance-b")
        self.assertEqual(blocked["status"], "NO_TASK")
        self.engine.answer_decision(decision["decision_id"], "Proceed", "answer-waiting")
        resumed = self.engine.claim_or_resume("zcode", "claim-after-answer", "instance-b")
        self.assertEqual(resumed["run_id"], claimed["run_id"])
        self.assertEqual(resumed["execution_status"], "RUNNING")

    def _expire_active_lease(self, run_id: str, attempt_no: int) -> None:
        self.engine.conn.execute(
            "UPDATE leases SET expires_at='2000-01-01T00:00:00Z' WHERE run_id=? AND attempt_no=?",
            (run_id, attempt_no),
        )
        self.engine.conn.commit()

    def test_active_lease_is_not_reconciled(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-active-lease", "instance-a")
        result = self.engine.reconcile_expired_leases()
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["unverifiable_runs"], [])
        self.assertEqual(self.engine.conn.execute(
            "SELECT execution_status FROM worker_runs WHERE run_id=?", (claimed["run_id"],)
        ).fetchone()["execution_status"], "RUNNING")

    def test_expired_running_lease_enters_unverifiable_and_emits_event(self) -> None:
        dispatched = self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-expire-running", "instance-a")
        self._expire_active_lease(claimed["run_id"], claimed["attempt_no"])
        result = self.engine.reconcile_expired_leases()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["unverifiable_runs"][0]["run_id"], claimed["run_id"])
        status = self.engine.poll_status(dispatched["task_group_id"])
        self.assertEqual(status["runs"][0]["execution_status"], "UNVERIFIABLE")
        self.assertIn("UNVERIFIABLE", [run["execution_status"] for run in status["unverifiable"]])
        event = self.engine.conn.execute(
            "SELECT payload_json FROM events WHERE run_id=? AND type='LEASE_EXPIRED'",
            (claimed["run_id"],),
        ).fetchone()
        self.assertIsNotNone(event)
        self.assertEqual(json.loads(event["payload_json"])["attempt_no"], claimed["attempt_no"])
        self.assertIn("unverifiable_since", json.loads(event["payload_json"]))

    def test_expired_ready_lease_enters_unverifiable(self) -> None:
        dispatched = self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-expire-ready", "instance-a")
        self._set_execution_status(claimed["run_id"], "READY")
        self._expire_active_lease(claimed["run_id"], claimed["attempt_no"])
        result = self.engine.reconcile_expired_leases()
        self.assertEqual(result["count"], 1)
        self.assertEqual(self.engine.poll_status(dispatched["task_group_id"])["runs"][0]["execution_status"], "UNVERIFIABLE")

    def test_unverifiable_run_reclaims_during_grace(self) -> None:
        dispatched = self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-unverifiable-reclaim", "instance-a")
        self._expire_active_lease(claimed["run_id"], claimed["attempt_no"])
        self.engine.reconcile_expired_leases()
        resumed = self.engine.claim_or_resume("zcode", "claim-reclaim", "instance-a")
        self.assertEqual(resumed["run_id"], claimed["run_id"])
        self.assertGreater(resumed["generation"], claimed["generation"])
        self.assertEqual(resumed["execution_status"], "RUNNING")
        self.assertEqual(self.engine.poll_status(dispatched["task_group_id"])["runs"][0]["execution_status"], "RUNNING")

    def test_unverifiable_run_reconcile_resume_same_attempt(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-unverifiable-resume", "instance-a")
        self._expire_active_lease(claimed["run_id"], claimed["attempt_no"])
        self.engine.reconcile_expired_leases()
        result = self.engine.reconcile_run(
            claimed["run_id"], "resume_same_attempt", "worker came back after grace", "reconcile-resume",
        )
        self.assertEqual(result["execution_status"], "READY")
        resumed = self.engine.claim_or_resume("zcode", "claim-after-resume", "instance-b")
        self.assertEqual(resumed["run_id"], claimed["run_id"])
        self.assertEqual(resumed["execution_status"], "RUNNING")

    def test_expired_waiting_codex_lease_remains_waiting(self) -> None:
        dispatched = self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-expire-waiting", "instance-a")
        self.engine.request_decision(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
            "question-expire-waiting", "QUESTION", "Waiting for answer",
        )
        self._expire_active_lease(claimed["run_id"], claimed["attempt_no"])
        result = self.engine.reconcile_expired_leases()
        self.assertEqual(result["count"], 0)
        self.assertEqual(self.engine.poll_status(dispatched["task_group_id"])["runs"][0]["execution_status"], "WAITING_CODEX")

    def test_invalid_decision_kind_rolls_back_with_protocol_error(self) -> None:
        dispatched = self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-invalid-kind", "instance-a")
        with self.assertRaises(ProtocolError) as context:
            self.engine.request_decision(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
                "question-invalid-kind", "INVALID", "Should not be persisted",
            )
        self.assertEqual(context.exception.code, "INVALID_KIND")
        status = self.engine.poll_status(dispatched["task_group_id"])
        self.assertEqual(status["decisions"], [])
        self.assertEqual(status["runs"][0]["execution_status"], "RUNNING")

    def _set_execution_status(self, run_id: str, status: str) -> None:
        self.engine.conn.execute(
            "UPDATE worker_runs SET execution_status=?,updated_at=? WHERE run_id=?",
            (status, _utc_now(), run_id),
        )
        self.engine.conn.commit()

    def _reconcile_decision_count(self, run_id: str) -> int:
        return int(self.engine.conn.execute(
            "SELECT COUNT(*) FROM reconcile_decisions WHERE run_id=?",
            (run_id,),
        ).fetchone()[0])

    def test_reconcile_submitted_only_cancel_allowed(self) -> None:
        dispatched = self._dispatch()
        run_id = dispatched["run_ids"][0]
        claimed = self.engine.claim_or_resume("zcode", "claim-submitted-reconcile", "instance-a")
        self.engine.submit_result(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
            "submit-reconcile-constraints", changed_files=[], untracked_files=[], worker_tests=[], artifacts=[],
        )
        for decision in ("resume_same_attempt", "new_attempt_retry", "mark_failed"):
            with self.assertRaises(ProtocolError) as context:
                self.engine.reconcile_run(run_id, decision, "late operation", f"reject-submitted-{decision}")
            self.assertEqual(context.exception.code, "INVALID_TRANSITION")
        self.assertEqual(self._reconcile_decision_count(run_id), 0)
        cancelled = self.engine.reconcile_run(run_id, "cancel", "codex cancelled submitted run", "cancel-submitted-reconcile")
        self.assertEqual(cancelled["execution_status"], "SUBMITTED")
        self.assertEqual(self._reconcile_decision_count(run_id), 1)

    def test_reconcile_failed_allows_only_new_attempt(self) -> None:
        dispatched = self._dispatch()
        run_id = dispatched["run_ids"][0]
        self._set_execution_status(run_id, "FAILED")
        for decision in ("resume_same_attempt", "mark_failed", "cancel"):
            with self.assertRaises(ProtocolError) as context:
                self.engine.reconcile_run(run_id, decision, "terminal attempt", f"reject-failed-{decision}")
            self.assertEqual(context.exception.code, "INVALID_TRANSITION")
        retried = self.engine.reconcile_run(run_id, "new_attempt_retry", "retry permitted after failed attempt", "retry-failed-run")
        self.assertEqual(retried["attempt_no"], 2)
        self.assertEqual(retried["execution_status"], "PENDING")

    def test_reconcile_cancelled_run_rejects_all_decisions(self) -> None:
        dispatched = self._dispatch()
        run_id = dispatched["run_ids"][0]
        self._set_execution_status(run_id, "CANCELLED")
        for decision in ("resume_same_attempt", "new_attempt_retry", "mark_failed", "cancel"):
            with self.assertRaises(ProtocolError) as context:
                self.engine.reconcile_run(run_id, decision, "cancelled terminal", f"reject-cancelled-{decision}")
            self.assertEqual(context.exception.code, "INVALID_TRANSITION")
        self.assertEqual(self._reconcile_decision_count(run_id), 0)

    def test_reconcile_reconciling_run_allows_all_recovery_decisions(self) -> None:
        dispatched = self._dispatch(worker_ids=["zcode", "qoder", "workbuddy", "codex"])
        decisions = {
            dispatched["run_ids"][0]: ("resume_same_attempt", "READY"),
            dispatched["run_ids"][1]: ("new_attempt_retry", "PENDING"),
            dispatched["run_ids"][2]: ("mark_failed", "FAILED"),
            dispatched["run_ids"][3]: ("cancel", "RECONCILING"),
        }
        for run_id in decisions:
            self._set_execution_status(run_id, "RECONCILING")
        for index, (run_id, (decision, expected_status)) in enumerate(decisions.items()):
            result = self.engine.reconcile_run(run_id, decision, "reconciling recovery", f"recover-{index}")
            self.assertEqual(result["decision"], decision)
            self.assertEqual(result["execution_status"], expected_status)

    def test_reconcile_same_idempotency_key_different_decision_conflicts(self) -> None:
        dispatched = self._dispatch()
        run_id = dispatched["run_ids"][0]
        self._set_execution_status(run_id, "RECONCILING")
        first = self.engine.reconcile_run(run_id, "resume_same_attempt", "safe resume", "same-reconcile-key")
        second = self.engine.reconcile_run(run_id, "resume_same_attempt", "safe resume", "same-reconcile-key")
        self.assertEqual(first, second)
        with self.assertRaises(ProtocolError) as context:
            self.engine.reconcile_run(run_id, "mark_failed", "changed decision", "same-reconcile-key")
        self.assertEqual(context.exception.code, "IDEMPOTENCY_CONFLICT")

    def test_cancel_blocks_late_submission(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-cancel", "instance-a")
        self.engine.cancel_group(self.engine.conn.execute("SELECT task_group_id FROM worker_runs WHERE run_id=?", (claimed["run_id"],)).fetchone()["task_group_id"])
        with self.assertRaises(ProtocolError) as context:
            self.engine.submit_result(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"], "submit-cancel",
                changed_files=[], untracked_files=[], worker_tests=[], artifacts=[],
            )
        self.assertEqual(context.exception.code, "CANCELLED_REJECTED")

    def test_reconcile_new_attempt(self) -> None:
        dispatched = self._dispatch()
        run_id = dispatched["run_ids"][0]
        self.engine.reconcile_run(run_id, "new_attempt_retry", "lease lost", "reconcile-001")
        resumed = self.engine.claim_or_resume("zcode", "claim-retry", "instance-b")
        self.assertEqual(resumed["attempt_no"], 2)

    def test_verification_and_group_success(self) -> None:
        dispatched = self._dispatch()
        run_id = dispatched["run_ids"][0]
        claimed = self.engine.claim_or_resume("zcode", "claim-verify", "instance-a")
        self.engine.submit_result(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"], "submit-verify",
            changed_files=[], untracked_files=[], worker_tests=[], artifacts=[],
        )
        self.engine.submit_verification(run_id, claimed["attempt_no"], "PASSED", "pytest", 0, "verify-001")
        status = self.engine.poll_status(dispatched["task_group_id"])
        self.assertEqual(status["group_status"], "SUCCEEDED")

    def test_renew_lease_extends_and_old_token_rejected(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-renew", "instance-a")
        renewed = self.engine.renew_lease(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"], "renew-001", extend_ms=120000,
        )
        self.assertTrue(renewed["lease_expires_at"] > claimed["lease_expires_at"])
        with self.assertRaises(ProtocolError) as context:
            self.engine.renew_lease(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"] - 1, claimed["owner_token"], "renew-stale", extend_ms=60000,
            )
        self.assertEqual(context.exception.code, "FENCE_REJECTED")

    def test_worker_write_success_implicitly_renews_lease(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-implicit", "instance-a")
        before = self.engine.conn.execute(
            "SELECT expires_at,last_progress_at FROM leases WHERE run_id=? AND attempt_no=?",
            (claimed["run_id"], claimed["attempt_no"]),
        ).fetchone()
        self.engine.checkpoint(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
            "checkpoint-implicit", {"step": 1},
        )
        after = self.engine.conn.execute(
            "SELECT expires_at,last_progress_at FROM leases WHERE run_id=? AND attempt_no=?",
            (claimed["run_id"], claimed["attempt_no"]),
        ).fetchone()
        self.assertTrue(after["expires_at"] > before["expires_at"])
        self.assertTrue(after["last_progress_at"] >= before["last_progress_at"])

    def test_worker_run_never_fences_out_during_long_activity(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-longrun", "instance-a")
        for step in range(1, 12):
            self.engine.checkpoint(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
                f"checkpoint-long-{step}", {"step": step},
            )
        status = self.engine.conn.execute(
            "SELECT execution_status FROM worker_runs WHERE run_id=?",
            (claimed["run_id"],),
        ).fetchone()
        self.assertEqual(status["execution_status"], "RUNNING")

    def test_publish_artifact_hash_mismatch_rejected(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-artifact", "instance-a")
        artifact_path = Path(self.attempt_dirs["zcode"]) / "artifact.txt"
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_text("hello", encoding="utf-8")
        wrong_hash = "0" * 64
        with self.assertRaises(ProtocolError) as context:
            self.engine.publish_artifact(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
                "artifact-hash-mismatch", "artifact.txt", str(artifact_path), wrong_hash,
            )
        self.assertEqual(context.exception.code, "HASH_MISMATCH")

    def test_publish_artifact_path_escape_rejected(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-escape", "instance-a")
        escaped_path = Path(self._temp.name) / "outside.txt"
        escaped_path.write_text("outside", encoding="utf-8")
        correct_hash = __import__("hashlib").sha256(escaped_path.read_bytes()).hexdigest()
        with self.assertRaises(ProtocolError) as context:
            self.engine.publish_artifact(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
                "artifact-escape", "outside.txt", str(escaped_path), correct_hash,
            )
        self.assertEqual(context.exception.code, "PATH_ESCAPED")

    def test_publish_artifact_matching_hash_accepted(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-artifact-ok", "instance-a")
        artifact_path = Path(self.attempt_dirs["zcode"]) / "artifact.txt"
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_text("hello", encoding="utf-8")
        actual_hash = __import__("hashlib").sha256(artifact_path.read_bytes()).hexdigest()
        result = self.engine.publish_artifact(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
            "artifact-ok", "artifact.txt", str(artifact_path), actual_hash,
        )
        self.assertIn("artifact_id", result)

    def test_publish_artifact_same_name_different_hash_settlement_failed(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-artifact-settlement", "instance-a")
        artifact_path = Path(self.attempt_dirs["zcode"]) / "artifact.txt"
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_text("hello", encoding="utf-8")
        first_hash = __import__("hashlib").sha256(artifact_path.read_bytes()).hexdigest()
        self.engine.publish_artifact(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
            "artifact-settlement-1", "artifact.txt", str(artifact_path), first_hash,
        )
        artifact_path.write_text("world", encoding="utf-8")
        second_hash = __import__("hashlib").sha256(artifact_path.read_bytes()).hexdigest()
        with self.assertRaises(ProtocolError) as context:
            self.engine.publish_artifact(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
                "artifact-settlement-2", "artifact.txt", str(artifact_path), second_hash,
            )
        self.assertEqual(context.exception.code, "SETTLEMENT_VERIFY_FAILED")
        self.assertEqual(context.exception.recovery["command"], "resubmit_with_same_idempotency_key")

    def test_submit_result_readback_mismatch_is_settlement_failed(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-submit-settlement", "instance-a")
        self.engine.conn.execute(
            "CREATE TRIGGER corrupt_manifest AFTER INSERT ON result_manifests BEGIN"
            " UPDATE result_manifests SET manifest_hash='corrupted' WHERE rowid=NEW.rowid; END"
        )
        self.engine.conn.commit()
        with self.assertRaises(ProtocolError) as context:
            self.engine.submit_result(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
                "submit-settlement", changed_files=["a.py"], untracked_files=[], worker_tests=[], artifacts=[],
            )
        self.assertEqual(context.exception.code, "SETTLEMENT_VERIFY_FAILED")
        self.assertEqual(context.exception.recovery["command"], "resubmit_with_same_idempotency_key")
        self.assertEqual(context.exception.recovery["context"]["idempotency_key"], "submit-settlement")

    def test_fence_rejected_carries_recovery_command(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-fence-recovery", "instance-a")
        self.engine.yield_lease(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"], "yield-fence",
        )
        second = self.engine.claim_or_resume("zcode", "claim-fence-recovery-2", "instance-b")
        with self.assertRaises(ProtocolError) as context:
            self.engine.checkpoint(
                second["run_id"], second["attempt_no"], claimed["generation"], claimed["owner_token"],
                "checkpoint-stale-recovery", {"stale": True},
            )
        self.assertEqual(context.exception.code, "FENCE_REJECTED")
        self.assertEqual(context.exception.recovery["command"], "claim_or_resume")
        self.assertEqual(context.exception.recovery["context"]["run_id"], claimed["run_id"])

    def test_terminal_rejected_recovery_is_null_command(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-terminal-recovery", "instance-a")
        self.engine.conn.execute(
            "UPDATE worker_runs SET execution_status='FAILED' WHERE run_id=?",
            (claimed["run_id"],),
        )
        self.engine.conn.commit()
        with self.assertRaises(ProtocolError) as context:
            self.engine.request_decision(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
                "decision-terminal", "QUESTION", "Should not reach decision",
            )
        self.assertEqual(context.exception.code, "TERMINAL_REJECTED")
        self.assertEqual(context.exception.recovery, {"command": None})

    def test_report_failure_moves_run_to_reconciling(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-failure", "instance-a")
        result = self.engine.report_failure(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
            "failure-001", "cannot proceed: missing input", error_code="MISSING_INPUT", details={"step": 2},
        )
        self.assertEqual(result["status"], "RECONCILING")
        run = self.engine.conn.execute(
            "SELECT execution_status FROM worker_runs WHERE run_id=?",
            (claimed["run_id"],),
        ).fetchone()
        self.assertEqual(run["execution_status"], "RECONCILING")
        event = self.engine.conn.execute(
            "SELECT type,payload_json FROM events WHERE run_id=? ORDER BY seq DESC LIMIT 1",
            (claimed["run_id"],),
        ).fetchone()
        self.assertEqual(event["type"], "WORKER_FAILURE_REPORTED")
        payload = json.loads(event["payload_json"])
        self.assertEqual(payload["error_code"], "MISSING_INPUT")

    def test_report_failure_after_submit_rejected(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-failure-late", "instance-a")
        self.engine.submit_result(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"], "submit-late-failure",
            changed_files=[], untracked_files=[], worker_tests=[], artifacts=[],
        )
        with self.assertRaises(ProtocolError) as context:
            self.engine.report_failure(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
                "failure-late", "late failure", error_code="LATE",
            )
        self.assertEqual(context.exception.code, "FENCE_REJECTED")
        run = self.engine.conn.execute(
            "SELECT execution_status FROM worker_runs WHERE run_id=?",
            (claimed["run_id"],),
        ).fetchone()
        self.assertEqual(run["execution_status"], "SUBMITTED")

    def test_report_failure_idempotency_same_key_same_result(self) -> None:
        self._dispatch()
        claimed = self.engine.claim_or_resume("zcode", "claim-failure-idem", "instance-a")
        first = self.engine.report_failure(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
            "failure-idem", "first failure", error_code="FAIL",
        )
        second = self.engine.report_failure(
            claimed["run_id"], claimed["attempt_no"], claimed["generation"], claimed["owner_token"],
            "failure-idem", "first failure", error_code="FAIL",
        )
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
