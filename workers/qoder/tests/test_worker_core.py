import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qoder_worker_mcp.core import ProtocolError, WORKER_ID, create_worker_core, open_worker_db


class WorkerCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.db_path = self.root / "state.db"
        self.conn = open_worker_db(self.db_path, bootstrap=True)
        self.core = create_worker_core(self.conn)

    def tearDown(self) -> None:
        self.conn.close()
        self._temp.cleanup()

    def _configure_ttl(self, ttl_ms: int) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key,value) VALUES('lease_ttl_ms',?)",
            (str(ttl_ms),),
        )
        self.conn.commit()
        self.core = create_worker_core(self.conn)

    def _seed_run(self, run_id: str = "run-qoder-1") -> dict[str, str]:
        dirs = {
            "worktree": str(self.root / run_id / "worktree"),
            "artifact": str(self.root / run_id / "artifact"),
        }
        Path(dirs["worktree"]).mkdir(parents=True, exist_ok=True)
        Path(dirs["artifact"]).mkdir(parents=True, exist_ok=True)
        self.conn.execute(
            """INSERT INTO task_groups(task_group_id,dispatch_id,title,task,base_repository,base_commit,acceptance_spec,status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            ("tg-" + run_id, "dispatch-" + run_id, "probe", "do probe", str(self.root), "abc", "file exists", "ACTIVE", "2026-11-28T00:00:00Z", "2026-11-28T00:00:00Z"),
        )
        self.conn.execute(
            """INSERT INTO worker_runs(run_id,task_group_id,worker_id,current_attempt,execution_status,verification_status,cancellation_status,created_at,updated_at)
            VALUES(?,?,?,1,'PENDING','NOT_STARTED','NONE',?,?)""",
            (run_id, "tg-" + run_id, WORKER_ID, "2026-11-28T00:00:00Z", "2026-11-28T00:00:00Z"),
        )
        self.conn.execute(
            "INSERT INTO attempts(run_id,attempt_no,worktree_dir,artifact_dir,status,checkpoint_json,started_at) VALUES(?,1,?,?,'PENDING','{}','2026-11-28T00:00:00Z')",
            (run_id, dirs["worktree"], dirs["artifact"]),
        )
        self.conn.commit()
        return {"run_id": run_id, **dirs}

    def _claim(self, claim_request_id: str, instance: str = "a"):
        return self.core.claim_or_resume({
            "worker_id": WORKER_ID,
            "claim_request_id": claim_request_id,
            "worker_instance_id": instance,
        })

    def _write_args(self, claim: dict, idempotency_key: str) -> dict:
        return {
            "run_id": claim["run_id"],
            "attempt_no": claim["attempt_no"],
            "generation": claim["generation"],
            "owner_token": claim["owner_token"],
            "idempotency_key": idempotency_key,
        }

    def test_missing_authoritative_db_is_not_bootstrapped(self) -> None:
        missing = self.root / "missing" / "state.db"
        with self.assertRaises(ProtocolError) as context:
            open_worker_db(missing)
        self.assertEqual(context.exception.code, "DB_NOT_INITIALIZED")
        self.assertFalse(missing.exists())

    def test_incompatible_schema_version_is_rejected(self) -> None:
        self.conn.execute("UPDATE schema_meta SET value='99' WHERE key='schema_version'")
        self.conn.commit()
        with self.assertRaises(ProtocolError) as context:
            open_worker_db(self.db_path)
        self.assertEqual(context.exception.code, "SCHEMA_INCOMPATIBLE")

    def test_secret_and_owner_token_use_authoritative_schema_meta(self) -> None:
        secret = self.conn.execute("SELECT value FROM schema_meta WHERE key='server_secret'").fetchone()[0]
        self.conn.execute("DELETE FROM server_secrets")
        self.conn.commit()
        seeded = self._seed_run()
        claim = self._claim("claim-secret-authority")
        expected = hashlib.sha256(f"{seeded['run_id']}:1:claim-secret-authority:{secret}".encode()).hexdigest()
        self.assertEqual(claim["owner_token"], expected)
        stored = self.conn.execute("SELECT owner_token_hash FROM leases WHERE run_id=?", (seeded["run_id"],)).fetchone()
        self.assertEqual(stored["owner_token_hash"], expected)

    def test_claim_can_target_one_queued_run_without_stealing_older_run(self) -> None:
        self._seed_run("run-qoder-older")
        self._seed_run("run-qoder-target")
        self.conn.execute(
            "UPDATE worker_runs SET created_at='2026-11-28T00:00:01Z' WHERE run_id='run-qoder-older'"
        )
        self.conn.execute(
            "UPDATE worker_runs SET created_at='2026-11-28T00:00:02Z' WHERE run_id='run-qoder-target'"
        )
        self.conn.commit()
        claimed = self._claim("claim-specific-default")
        self.assertEqual(claimed["run_id"], "run-qoder-older")
        self.core.yield_lease(self._write_args(claimed, "release-older"))
        targeted = self.core.claim_or_resume({
            "worker_id": WORKER_ID,
            "claim_request_id": "claim-target-only",
            "run_id": "run-qoder-target",
        })
        self.assertEqual(targeted["run_id"], "run-qoder-target")

    def test_double_claim_returns_busy_and_preserves_single_owner(self) -> None:
        self._seed_run()
        first = self._claim("claim-first", "instance-a")
        second = self._claim("claim-second", "instance-b")
        self.assertEqual(second["status"], "BUSY")
        self.conn.commit()
        stored = self.conn.execute("SELECT generation,worker_instance_id FROM leases WHERE run_id=?", (first["run_id"],)).fetchone()
        self.assertEqual(stored["generation"], 1)
        self.assertEqual(stored["worker_instance_id"], "instance-a")

    def test_same_claim_request_recovers_identical_authorization(self) -> None:
        self._seed_run()
        first = self._claim("claim-loss")
        retry = self._claim("claim-loss")
        self.assertEqual(first["generation"], retry["generation"])
        self.assertEqual(first["owner_token"], retry["owner_token"])

    def test_old_generation_and_wrong_owner_token_are_fenced(self) -> None:
        self._seed_run()
        first = self._claim("claim-old")
        self.core.yield_lease(self._write_args(first, "yield-old"))
        second = self._claim("claim-new", "instance-b")
        old = self._write_args(first, "checkpoint-old")
        with self.assertRaises(ProtocolError) as generation_context:
            self.core.checkpoint({**old, "checkpoint_json": {"stale": True}})
        self.assertEqual(generation_context.exception.code, "FENCE_REJECTED")
        wrong = self._write_args(second, "checkpoint-wrong")
        wrong["owner_token"] = "forged"
        with self.assertRaises(ProtocolError) as token_context:
            self.core.checkpoint({**wrong, "checkpoint_json": {"stale": True}})
        self.assertEqual(token_context.exception.code, "FENCE_REJECTED")

    def test_expired_lease_is_swept_to_reconciling_before_claim(self) -> None:
        seeded = self._seed_run()
        claim = self._claim("claim-expiry")
        self.conn.execute("UPDATE leases SET expires_at='2000-01-01T00:00:00Z' WHERE run_id=?", (seeded["run_id"],))
        self.conn.commit()
        result = self._claim("claim-after-expiry", "instance-b")
        self.assertEqual(result["status"], "RECONCILING")
        self.assertEqual(result["run_id"], seeded["run_id"])
        run = self.conn.execute("SELECT execution_status FROM worker_runs WHERE run_id=?", (seeded["run_id"],)).fetchone()
        self.assertEqual(run["execution_status"], "RECONCILING")
        self.assertIsNotNone(self.conn.execute(
            "SELECT seq FROM events WHERE run_id=? AND type='LEASE_EXPIRED'",
            (seeded["run_id"],),
        ).fetchone())
        void_claim = claim

    def test_checkpoint_idempotency_replays_result_and_detects_conflict(self) -> None:
        self._seed_run()
        claim = self._claim("claim-idempotency")
        args = self._write_args(claim, "checkpoint-repeat")
        first = self.core.checkpoint({**args, "checkpoint_json": {"step": 1}})
        replay = self.core.checkpoint({**args, "checkpoint_json": {"step": 1}})
        self.assertEqual(first, replay)
        with self.assertRaises(ProtocolError) as context:
            self.core.checkpoint({**args, "checkpoint_json": {"step": 2}})
        self.assertEqual(context.exception.code, "IDEMPOTENCY_CONFLICT")
        events = self.conn.execute(
            "SELECT COUNT(*) FROM events WHERE run_id=? AND type='CHECKPOINT_SAVED'",
            (claim["run_id"],),
        ).fetchone()[0]
        self.assertEqual(events, 1)

    def test_renew_lease_extends_and_caps_duration(self) -> None:
        self._seed_run()
        self._configure_ttl(1000)
        with patch("qoder_worker_mcp.core.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2030, 1, 1, tzinfo=timezone.utc)
            claim = self._claim("claim-renew")
            renewed = self.core.renew_lease({**self._write_args(claim, "renew-1"), "extend_ms": 5000})
        self.assertEqual(renewed["lease_expires_at"], "2030-01-01T00:00:02.000Z")

    def test_write_success_implicitly_renews_lease_for_ten_rounds(self) -> None:
        self._seed_run()
        self._configure_ttl(50)
        with patch("qoder_worker_mcp.core.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2030, 1, 1, tzinfo=timezone.utc)
            claim = self._claim("claim-implicit")
            for index in range(10):
                clock.now.return_value += timedelta(milliseconds=15)
                args = self._write_args(claim, f"checkpoint-implicit-{index}")
                self.core.checkpoint({**args, "checkpoint_json": {"index": index}})
        lease = self.conn.execute(
            "SELECT expires_at,released_at FROM leases WHERE run_id=?",
            (claim["run_id"],),
        ).fetchone()
        self.assertIsNone(lease["released_at"])
        self.assertEqual(lease["expires_at"], "2030-01-01T00:00:00.550Z")

    def test_yield_then_answered_decision_is_consumed_by_next_generation(self) -> None:
        self._seed_run()
        first = self._claim("claim-question")
        decision = self.core.request_decision({
            **self._write_args(first, "question-1"),
            "kind": "QUESTION",
            "question": "继续创建 probe.txt 吗?",
        })
        self.core.yield_lease(self._write_args(first, "yield-question"))
        self.conn.execute("UPDATE worker_runs SET execution_status='READY' WHERE run_id=?", (first["run_id"],))
        self.conn.execute(
            "INSERT INTO decision_answers(decision_id,answer_version,answer,actor,idempotency_key,created_at) VALUES(?,?,?,?,?,?)",
            (decision["decision_id"], 1, "允许", "codex", "answer-1", "2026-11-28T00:00:00Z"),
        )
        self.conn.execute(
            "UPDATE decision_requests SET status='ANSWERED',answer_version=1,answered_at=? WHERE decision_id=?",
            ("2026-11-28T00:00:00Z", decision["decision_id"]),
        )
        self.conn.commit()
        second = self._claim("claim-resume", "instance-b")
        self.assertEqual(second["generation"], first["generation"] + 1)
        self.assertEqual(second["pending_decisions"][0]["answer"], "允许")

    def test_publish_artifact_enforces_attempt_directory_and_actual_hash(self) -> None:
        seeded = self._seed_run()
        claim = self._claim("claim-artifact")
        artifact = Path(seeded["artifact"]) / "probe.txt"
        artifact.write_text("qoder\n", encoding="utf-8")
        outside = self.root / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        args = self._write_args(claim, "artifact-outside")
        with self.assertRaises(ProtocolError) as escape:
            self.core.publish_artifact({**args, "name": "outside", "path": str(outside)})
        self.assertEqual(escape.exception.code, "PATH_ESCAPE")
        bad_args = self._write_args(claim, "artifact-bad-hash")
        with self.assertRaises(ProtocolError) as mismatch:
            self.core.publish_artifact({**bad_args, "name": "probe", "path": str(artifact), "sha256": "0" * 64})
        self.assertEqual(mismatch.exception.code, "HASH_MISMATCH")
        good_args = self._write_args(claim, "artifact-good")
        result = self.core.publish_artifact({**good_args, "name": "probe", "path": str(artifact)})
        self.assertTrue(result["artifact_id"])
        stored = self.conn.execute("SELECT sha256 FROM artifacts WHERE artifact_id=?", (result["artifact_id"],)).fetchone()
        import hashlib
        self.assertEqual(stored["sha256"], hashlib.sha256(artifact.read_bytes()).hexdigest())

    def test_submit_result_freezes_manifest_and_terminal_state(self) -> None:
        seeded = self._seed_run()
        claim = self._claim("claim-submit")
        artifact = Path(seeded["artifact"]) / "result.txt"
        artifact.write_text("done", encoding="utf-8")
        args = self._write_args(claim, "submit-first")
        first = self.core.submit_result({
            **args,
            "changed_files": ["probe.txt"],
            "untracked_files": [],
            "worker_tests": [{"command": "python -m unittest", "exit_code": 0}],
            "artifacts": [{"name": "result", "path": str(artifact)}],
        })
        replay = self.core.submit_result({
            **args,
            "changed_files": ["probe.txt"],
            "untracked_files": [],
            "worker_tests": [{"command": "python -m unittest", "exit_code": 0}],
            "artifacts": [{"name": "result", "path": str(artifact)}],
        })
        self.assertEqual(first["manifest_hash"], replay["manifest_hash"])
        run = self.conn.execute("SELECT execution_status FROM worker_runs WHERE run_id=?", (claim["run_id"],)).fetchone()
        self.assertEqual(run["execution_status"], "SUBMITTED")
        late = self._write_args(claim, "submit-late")
        with self.assertRaises(ProtocolError) as context:
            self.core.report_event({**late, "type": "progress", "payload": {"late": True}})
        self.assertEqual(context.exception.code, "TERMINAL_REJECTED")

    def test_same_name_artifact_preserves_published_content(self) -> None:
        seeded = self._seed_run()
        claim = self._claim("claim-duplicates")
        artifact = Path(seeded["artifact"]) / "result.txt"
        artifact.write_text("first", encoding="utf-8")
        entry = {"name": "result", "path": str(artifact)}
        first = self.core.publish_artifact({**self._write_args(claim, "first"), **entry})
        self.assertEqual(self.core.publish_artifact({**self._write_args(claim, "same"), **entry}), first)
        artifact.write_text("changed", encoding="utf-8")
        with self.assertRaises(ProtocolError) as publish:
            self.core.publish_artifact({**self._write_args(claim, "changed"), **entry})
        self.assertEqual(publish.exception.code, "ARTIFACT_CONFLICT")
        with self.assertRaises(ProtocolError) as submit:
            self.core.submit_result({**self._write_args(claim, "submit"), "artifacts": [entry]})
        self.assertEqual(submit.exception.code, "ARTIFACT_CONFLICT")
        row = self.conn.execute("SELECT sha256 FROM artifacts WHERE artifact_id=?", (first["artifact_id"],)).fetchone()
        self.assertEqual(row["sha256"], first["sha256"])

    def test_startup_checks_database_protocol_version(self) -> None:
        self.conn.execute("UPDATE schema_meta SET value='1.0.0' WHERE key='protocol_version'")
        open_worker_db(self.db_path).close()
        self.conn.execute("UPDATE schema_meta SET value='99.0.0' WHERE key='protocol_version'")
        with self.assertRaises(ProtocolError) as context:
            open_worker_db(self.db_path)
        self.assertEqual(context.exception.code, "PROTOCOL_INCOMPATIBLE")

    def test_checkpoint_unicode_payload_is_stored_as_ascii_json(self) -> None:
        self._seed_run()
        claim = self._claim("claim-unicode")
        self.core.checkpoint({
            **self._write_args(claim, "checkpoint-unicode"),
            "checkpoint_json": {"answer": "允许 ✅ 中文", "phase": "round3"},
        })
        stored = self.conn.execute(
            "SELECT checkpoint_json FROM attempts WHERE run_id=? AND attempt_no=1",
            (claim["run_id"],),
        ).fetchone()["checkpoint_json"]
        self.assertTrue(stored.isascii())
        self.assertEqual(json.loads(stored)["answer"], "允许 ✅ 中文")

    def test_publish_accepts_hash_recomputed_from_current_bytes(self) -> None:
        seeded = self._seed_run()
        claim = self._claim("claim-publish-current")
        artifact = Path(seeded["artifact"]) / "current.txt"
        artifact.write_text("current bytes", encoding="utf-8")
        actual = hashlib.sha256(artifact.read_bytes()).hexdigest()
        result = self.core.publish_artifact({
            **self._write_args(claim, "publish-current"),
            "name": "current",
            "path": str(artifact),
            "sha256": actual,
        })
        self.assertTrue(result["artifact_id"])
        self.assertEqual(result["sha256"], actual)

    def test_publish_recomputes_hash_after_external_file_change(self) -> None:
        seeded = self._seed_run()
        claim = self._claim("claim-publish-external-change")
        artifact = Path(seeded["artifact"]) / "changing.txt"
        artifact.write_text("old content", encoding="utf-8")
        old_hash = hashlib.sha256(artifact.read_bytes()).hexdigest()
        artifact.write_text("new content after external write", encoding="utf-8")
        new_hash = hashlib.sha256(artifact.read_bytes()).hexdigest()
        self.assertNotEqual(old_hash, new_hash)
        accepted = self.core.publish_artifact({
            **self._write_args(claim, "publish-new-hash"),
            "name": "changing",
            "path": str(artifact),
            "sha256": new_hash,
        })
        stored = self.conn.execute(
            "SELECT sha256 FROM artifacts WHERE artifact_id=?",
            (accepted["artifact_id"],),
        ).fetchone()
        self.assertEqual(stored["sha256"], new_hash)
        with self.assertRaises(ProtocolError) as context:
            self.core.publish_artifact({
                **self._write_args(claim, "publish-old-hash"),
                "name": "changing-old",
                "path": str(artifact),
                "sha256": old_hash,
            })
        self.assertEqual(context.exception.code, "HASH_MISMATCH")

    def test_publish_then_submit_scenario_freezes_current_artifact_hash(self) -> None:
        seeded = self._seed_run()
        claim = self._claim("claim-publish-submit-scenario")
        artifact = Path(seeded["artifact"]) / "scenario.txt"
        artifact.write_text("first", encoding="utf-8")
        artifact.write_text("final", encoding="utf-8")
        actual = hashlib.sha256(artifact.read_bytes()).hexdigest()
        self.core.publish_artifact({
            **self._write_args(claim, "scenario-publish"),
            "name": "scenario",
            "path": str(artifact),
            "sha256": actual,
        })
        result = self.core.submit_result({
            **self._write_args(claim, "scenario-submit"),
            "changed_files": [],
            "untracked_files": [],
            "worker_tests": [],
            "artifacts": [{"name": "scenario", "path": str(artifact), "sha256": actual}],
        })
        manifest = self.conn.execute(
            "SELECT manifest_json FROM result_manifests WHERE run_id=? AND attempt_no=1",
            (claim["run_id"],),
        ).fetchone()
        manifest_data = json.loads(manifest["manifest_json"])
        self.assertEqual(result["manifest_hash"], self.conn.execute(
            "SELECT manifest_hash FROM result_manifests WHERE run_id=? AND attempt_no=1",
            (claim["run_id"],),
        ).fetchone()["manifest_hash"])
        self.assertEqual(manifest_data["artifacts"][0]["sha256"], actual)

    def test_report_failure_moves_run_to_reconciling_and_releases_lease(self) -> None:
        seeded = self._seed_run()
        claim = self._claim("claim-report-failure")
        result = self.core.report_failure({
            **self._write_args(claim, "failure-report-1"),
            "reason": "required input is missing",
            "error_code": "MISSING_INPUT",
            "details": {"missing": "input.csv"},
        })
        self.assertEqual(result, {"status": "RECONCILING", "attempt_no": 1})
        run = self.conn.execute(
            "SELECT execution_status FROM worker_runs WHERE run_id=?",
            (seeded["run_id"],),
        ).fetchone()
        attempt = self.conn.execute(
            "SELECT status FROM attempts WHERE run_id=? AND attempt_no=1",
            (seeded["run_id"],),
        ).fetchone()
        lease = self.conn.execute(
            "SELECT released_at FROM leases WHERE run_id=? AND attempt_no=1",
            (seeded["run_id"],),
        ).fetchone()
        event = self.conn.execute(
            "SELECT payload_json FROM events WHERE run_id=? AND type='WORKER_FAILURE_REPORTED'",
            (seeded["run_id"],),
        ).fetchone()
        self.assertEqual(run["execution_status"], "RECONCILING")
        self.assertEqual(attempt["status"], "FAILED")
        self.assertIsNotNone(lease["released_at"])
        payload = json.loads(event["payload_json"])
        self.assertEqual(payload["reason"], "required input is missing")
        self.assertEqual(payload["error_code"], "MISSING_INPUT")
        self.assertEqual(payload["details"], {"missing": "input.csv"})

    def test_report_failure_idempotent_replay_returns_original_result(self) -> None:
        self._seed_run()
        claim = self._claim("claim-report-failure-idempotent")
        args = {
            **self._write_args(claim, "failure-report-idempotent"),
            "reason": "dependency unavailable",
            "error_code": "DEPENDENCY_FAILED",
            "details": {"dependency": "network"},
        }
        first = self.core.report_failure(args)
        second = self.core.report_failure(dict(args))
        self.assertEqual(first, second)
        event_count = self.conn.execute(
            "SELECT COUNT(*) FROM events WHERE run_id=? AND type='WORKER_FAILURE_REPORTED'",
            (claim["run_id"],),
        ).fetchone()[0]
        self.assertEqual(event_count, 1)

    def test_cancellation_rejects_late_worker_write(self) -> None:
        self._seed_run()
        claim = self._claim("claim-cancel")
        self.conn.execute("UPDATE worker_runs SET cancellation_status='REQUESTED' WHERE run_id=?", (claim["run_id"],))
        self.conn.commit()
        with self.assertRaises(ProtocolError) as context:
            self.core.submit_result({
                **self._write_args(claim, "submit-after-cancel"),
                "changed_files": [], "untracked_files": [], "worker_tests": [], "artifacts": [],
            })
        self.assertEqual(context.exception.code, "CANCELLED_REJECTED")
        self.assertEqual(self.conn.execute("SELECT execution_status FROM worker_runs WHERE run_id=?", (claim["run_id"],)).fetchone()["execution_status"], "RUNNING")

    def test_worker_cannot_touch_another_worker_run(self) -> None:
        self._seed_run()
        self.conn.execute("UPDATE worker_runs SET worker_id='zcode' WHERE run_id='run-qoder-1'")
        self.conn.commit()
        result = self._claim("claim-cross-worker")
        self.assertEqual(result["status"], "NO_TASK")


if __name__ == "__main__":
    unittest.main()
