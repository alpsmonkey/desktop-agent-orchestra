import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from orchestration_mcp.core import OrchestrationEngine, ProtocolError
from orchestration_mcp.server import (
    MCP_PROTOCOL_VERSION,
    build_tool_registry,
    dispatch_tool,
    handle_request,
    tool_definitions,
)


EXPECTED_TOOLS = {
    "dispatch_group",
    "poll_status",
    "answer_decision",
    "cancel_group",
    "coordinate_next",
    "submit_verification",
    "reconcile_run",
    "get_artifacts",
}


class OrchestrationServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._temp.name) / "state.db"
        self.engine = OrchestrationEngine(self.db_path)

    def tearDown(self) -> None:
        self.engine.close()
        self._temp.cleanup()

    def test_all_orchestration_tools_are_registered(self) -> None:
        registry = build_tool_registry(self.engine)
        self.assertEqual(set(registry), EXPECTED_TOOLS)
        for name, handler in registry.items():
            self.assertTrue(callable(handler))
            self.assertEqual(handler.__name__, name)

    def test_tool_definitions_match_registry(self) -> None:
        tools = tool_definitions()
        self.assertEqual({tool["name"] for tool in tools}, EXPECTED_TOOLS)
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertIn("properties", tool["inputSchema"])

    def test_initialize_and_tools_list(self) -> None:
        initialized = handle_request(self.engine, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(initialized["result"]["protocolVersion"], MCP_PROTOCOL_VERSION)
        self.assertIn("tools", initialized["result"]["capabilities"])
        listed = handle_request(self.engine, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        self.assertEqual({tool["name"] for tool in listed["result"]["tools"]}, EXPECTED_TOOLS)

    def test_dispatch_tool_returns_mcp_text_result(self) -> None:
        result = dispatch_tool(
            self.engine,
            "dispatch_group",
            {
                "dispatch_id": "server-dispatch",
                "worker_ids": ["qoder"],
                "title": "server test",
                "task": "return result",
                "base_repository": "/tmp/repo",
                "base_commit": "abc123",
                "acceptance_spec": "manual",
                "attempt_dirs": {"qoder": str(Path(self._temp.name) / "qoder")},
            },
        )
        self.assertFalse(result.get("isError", False))
        payload = json.loads(result["content"][0]["text"])
        self.assertIn("task_group_id", payload)

    def test_protocol_error_maps_to_mcp_error_without_stack(self) -> None:
        result = dispatch_tool(self.engine, "poll_status", {"task_group_id": "missing"})
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["error"]["code"], "GROUP_NOT_FOUND")
        self.assertIn("message", payload["error"])
        self.assertNotIn("Traceback", result["content"][0]["text"])

    def test_stdio_server_starts_and_prints_banner(self) -> None:
        root = Path(__file__).resolve().parent.parent
        env = os.environ.copy()
        env["ORCHESTRATION_DB"] = str(Path(self._temp.name) / "server-run.db")
        completed = subprocess.run(
            [sys.executable, str(root / "orchestrator-run_server.py")],
            cwd=str(root),
            env=env,
            input="",
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("orchestration-mcp server started", completed.stderr)
        self.assertIn("protocol_version=1.1.0", completed.stderr)
        self.assertIn("schema_version=1", completed.stderr)

    def test_tool_error_serializes_recovery_when_present(self) -> None:
        from orchestration_mcp.server import _tool_error

        exc = ProtocolError("FENCE_REJECTED", "stale", {"command": "claim_or_resume", "context": {"run_id": "r1"}})
        result = _tool_error(exc)
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["error"]["code"], "FENCE_REJECTED")
        self.assertEqual(payload["error"]["recovery"]["command"], "claim_or_resume")

    def test_tool_error_omits_recovery_when_absent(self) -> None:
        from orchestration_mcp.server import _tool_error

        exc = ProtocolError("GROUP_NOT_FOUND")
        result = _tool_error(exc)
        payload = json.loads(result["content"][0]["text"])
        self.assertNotIn("recovery", payload["error"])


if __name__ == "__main__":
    unittest.main()
