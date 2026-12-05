import tempfile
import unittest
from pathlib import Path

from orchestration_mcp.core import OrchestrationEngine, ProtocolError


class ContextPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.engine = OrchestrationEngine(Path(self._temp.name) / "state.db")

    def tearDown(self) -> None:
        self.engine.close()
        self._temp.cleanup()

    def _dispatch(self, task: str, spec: str, dispatch_id: str = "d-001") -> dict:
        return self.engine.dispatch_group(
            dispatch_id=dispatch_id,
            worker_ids=["zcode"],
            title="t",
            task=task,
            base_repository="/tmp/repo",
            base_commit="abc123",
            acceptance_spec=spec,
            attempt_dirs={"zcode": str(Path(self._temp.name) / "zcode")},
        )

    def test_warnings_when_task_not_self_contained(self) -> None:
        result = self._dispatch("implement function", "short")
        joined = " ".join(result.get("warnings", []))
        self.assertIn("TASK_NO_ABSOLUTE_PATH", joined)
        self.assertIn("ACCEPTANCE_SPEC_TOO_SHORT", joined)

    def test_no_warnings_when_self_contained(self) -> None:
        result = self._dispatch(
            "edit C:/work/repo/a.py and add tests",
            "pytest passes and a.py exports foo()",
        )
        self.assertNotIn("warnings", result)

    def test_warnings_replayed_on_idempotent_dispatch(self) -> None:
        first = self._dispatch("implement function", "short")
        second = self._dispatch("implement function", "short")
        self.assertEqual(first.get("warnings"), second.get("warnings"))

    def test_claim_response_has_context_policy(self) -> None:
        self._dispatch("edit C:/work/a.py", "pytest passes and file exists")
        claimed = self.engine.claim_or_resume("zcode", "claim-001", "inst-a")
        self.assertIn("context_policy", claimed)
        self.assertIn("IGNORE_SESSION_HISTORY_AND_MEMORY", claimed["context_policy"])

    def test_fence_rejected_carries_recovery(self) -> None:
        self._dispatch("edit C:/work/a.py", "pytest passes and file exists")
        claimed = self.engine.claim_or_resume("zcode", "claim-001", "inst-a")
        with self.assertRaises(ProtocolError) as ctx:
            self.engine.checkpoint(
                claimed["run_id"], claimed["attempt_no"], claimed["generation"],
                "bad-token", "cp-001", {"x": 1},
            )
        self.assertEqual(ctx.exception.code, "FENCE_REJECTED")
        self.assertEqual(ctx.exception.recovery["command"], "claim_or_resume")
        self.assertEqual(ctx.exception.recovery["context"]["run_id"], claimed["run_id"])


if __name__ == "__main__":
    unittest.main()
