import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qoder_worker_mcp.core import ProtocolError, WORKER_ID, create_worker_core, open_worker_db
from qoder_worker_mcp.server import MCP_PROTOCOL_VERSION, build_tool_registry, dispatch_tool, handle_request, tool_definitions


EXPECTED_TOOLS = {
    "claim_or_resume",
    "renew_lease",
    "checkpoint",
    "yield",
    "report_event",
    "request_decision",
    "publish_artifact",
    "submit_result",
    "report_failure",
}


class WorkerServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.db_path = self.root / "state.db"
        self.conn = open_worker_db(self.db_path, bootstrap=True)
        self.core = create_worker_core(self.conn)

    def tearDown(self) -> None:
        self.conn.close()
        self._temp.cleanup()

    def test_all_worker_tools_are_registered(self) -> None:
        registry = build_tool_registry(self.core)
        self.assertEqual(set(registry), EXPECTED_TOOLS)
        for name, handler in registry.items():
            self.assertTrue(callable(handler))
            self.assertIn(name, {"yield", "claim_or_resume", "renew_lease", "checkpoint", "report_event", "request_decision", "publish_artifact", "submit_result", "report_failure"})

    def test_tool_definitions_match_registry(self) -> None:
        tools = tool_definitions()
        self.assertEqual({tool["name"] for tool in tools}, EXPECTED_TOOLS)
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertIn("required", tool["inputSchema"])

    def test_initialize_and_tools_list(self) -> None:
        response = handle_request(self.core, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(response["result"]["protocolVersion"], MCP_PROTOCOL_VERSION)
        self.assertEqual(response["result"]["worker_id"], WORKER_ID)
        listed = handle_request(self.core, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        self.assertEqual({tool["name"] for tool in listed["result"]["tools"]}, EXPECTED_TOOLS)

    def test_protocol_error_maps_to_mcp_error_without_stack(self) -> None:
        result = dispatch_tool(self.core, "claim_or_resume", {"worker_id": "qoder"})
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["error"]["code"], "CLAIM_REQUEST_REQUIRED")
        self.assertNotIn("Traceback", result["content"][0]["text"])

    def test_stdio_server_starts_with_database_environment(self) -> None:
        env = os.environ.copy()
        env["ORCHESTRATION_DB"] = str(self.root / "server.db")
        env["ORCHESTRATION_BOOTSTRAP"] = "1"
        completed = subprocess.run(
            [sys.executable, str(ROOT / "run_worker_server.py")],
            cwd=str(ROOT),
            env=env,
            input="",
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("qoder-worker-mcp server started", completed.stderr)
        self.assertIn("protocol_version=1.0.0", completed.stderr)
        self.assertIn("schema_version=1", completed.stderr)


if __name__ == "__main__":
    unittest.main()
