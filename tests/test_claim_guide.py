import tempfile
import unittest
from pathlib import Path

from orchestration_mcp.core import OrchestrationEngine
from qoder_worker_mcp.core import create_worker_core, open_worker_db


class ClaimGuideTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._temp.name) / "state.db"
        self.engine = OrchestrationEngine(self.db_path)
        self.engine.dispatch_group(
            dispatch_id="guide-001",
            worker_ids=["qoder"],
            title="t",
            task="C:/work/a.py",
            base_repository="C:/repo",
            base_commit="abc123",
            acceptance_spec="pytest passes and file exists",
            attempt_dirs={"qoder": str(Path(self._temp.name) / "attempt")},
        )
        self.conn = open_worker_db(self.db_path, bootstrap=False)
        self.core = create_worker_core(self.conn)

    def tearDown(self) -> None:
        self.conn.close()
        self.engine.close()
        self._temp.cleanup()

    def test_claim_response_carries_guide_and_context_policy(self) -> None:
        result = self.core.claim_or_resume(
            {"worker_id": "qoder", "claim_request_id": "c1", "worker_instance_id": "i1"}
        )
        self.assertEqual(result.get("guide_version"), "1.1.0")
        self.assertIn("guide", result)
        self.assertIn("IGNORE_SESSION_HISTORY_AND_MEMORY", result["context_policy"])

    def test_db_writes_worker_guide_at_migration(self) -> None:
        row = self.engine.conn.execute(
            "SELECT value FROM schema_meta WHERE key='worker_guide'"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertIn("唯一事实源", row["value"])


if __name__ == "__main__":
    unittest.main()
