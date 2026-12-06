"""Black-box conformance test driver for desktop worker MCP servers.

Drives a worker over stdio (JSON-RPC) against an orchestrator-owned temporary
database. Covers the protocol contract from plan §5.

Usage:
  python conformance/conformance.py --worker-cmd "python run_worker_server.py"

Environment:
  ORCHESTRATION_DB is set to a temporary database that the orchestrator
  initializes before spawning the worker.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from orchestration_mcp.core import OrchestrationEngine  # noqa: E402
from orchestration_mcp.version import PROTOCOL_VERSION  # noqa: E402


class WorkerClient:
    def __init__(self, command: str, cwd: str, env_extra: dict):
        env = os.environ.copy()
        env.update(env_extra)
        self.proc = subprocess.Popen(
            command,
            shell=True,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self._next_id = 0

    def call(self, method: str, params: dict | None = None) -> dict:
        self._next_id += 1
        request = {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params or {}}
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            stderr = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"worker closed stdout. stderr: {stderr[-500:]}")
        return json.loads(line)

    def tool(self, name: str, arguments: dict) -> dict:
        response = self.call("tools/call", {"name": name, "arguments": arguments})
        result = response.get("result") or {}
        if result.get("isError"):
            content = result.get("content") or []
            payload = json.loads(content[0]["text"]) if content else {}
            error = payload.get("error")
            if isinstance(error, str):
                error = {"code": error, "message": payload.get("message", "")}
            elif error is None:
                error = dict(payload)
            return {"error": error}
        content = result.get("content") or []
        return json.loads(content[0]["text"]) if content else {}

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        self.proc.wait(timeout=10)


class ConformanceSuite:
    def __init__(self, client: WorkerClient, engine: OrchestrationEngine, tmp: Path):
        self.client = client
        self.engine = engine
        self.tmp = tmp
        self.passed: list[str] = []
        self.failed: list[tuple[str, str]] = []

    def check(self, name: str, condition: bool, detail: str = "") -> None:
        if condition:
            self.passed.append(name)
        else:
            self.failed.append((name, detail))

    def dispatch(self, dispatch_id: str, worker_id: str) -> dict:
        attempt_dir = self.tmp / f"attempt-{dispatch_id}"
        attempt_dir.mkdir(parents=True, exist_ok=True)
        return self.engine.dispatch_group(
            dispatch_id=dispatch_id,
            worker_ids=[worker_id],
            title="conformance",
            task=f"edit {attempt_dir / 'hello.txt'} to contain hello",
            base_repository=str(self.tmp / "repo"),
            base_commit="abc123",
            acceptance_spec="hello.txt exists in the attempt worktree and contains hello",
            attempt_dirs={worker_id: str(attempt_dir)},
        )

    def run(self, worker_id: str = "qoder") -> None:
        init = self.client.call("initialize", {})
        announced_version = init.get("result", {}).get("protocol_version")
        self.check("initialize returns the current protocol_version", announced_version == PROTOCOL_VERSION, str(announced_version))

        d1 = self.dispatch("conf-no-task", worker_id)
        claim = self.client.tool("claim_or_resume", {"worker_id": worker_id, "claim_request_id": f"conf-{time.time_ns()}", "worker_instance_id": "conf"})
        self.check("claim returns run_id", claim.get("run_id") == d1["run_ids"][0], json.dumps(claim)[:300])
        self.check("claim carries guide and guide_version", claim.get("guide_version") == PROTOCOL_VERSION and bool(claim.get("guide")), str(claim.get("guide_version")))
        self.check("claim carries context_policy", "IGNORE_SESSION_HISTORY" in str(claim.get("context_policy", "")), str(claim.get("context_policy")))

        run_id = claim["run_id"]
        attempt_no = claim["attempt_no"]
        stale = self.client.tool("checkpoint", {"run_id": run_id, "attempt_no": attempt_no, "generation": claim["generation"], "owner_token": "bad", "idempotency_key": "conf-fence", "checkpoint_json": {"step": 1}})
        self.check("old token rejected as FENCE_REJECTED", stale.get("error", {}).get("code") == "FENCE_REJECTED", json.dumps(stale)[:200])

        cp = self.client.tool("checkpoint", {"run_id": run_id, "attempt_no": attempt_no, "generation": claim["generation"], "owner_token": claim["owner_token"], "idempotency_key": "conf-cp1", "checkpoint_json": {"phase": "half"}})
        self.check("checkpoint accepted", "error" not in cp, json.dumps(cp)[:200])

        replay = self.client.tool("checkpoint", {"run_id": run_id, "attempt_no": attempt_no, "generation": claim["generation"], "owner_token": claim["owner_token"], "idempotency_key": "conf-cp1", "checkpoint_json": {"phase": "half"}})
        self.check("checkpoint idempotent replay", replay == cp, json.dumps(replay)[:200])

        decision = self.client.tool("request_decision", {"run_id": run_id, "attempt_no": attempt_no, "generation": claim["generation"], "owner_token": claim["owner_token"], "idempotency_key": "conf-dec1", "kind": "QUESTION", "question": "utf8?"})
        self.check("decision created", "decision_id" in decision, json.dumps(decision)[:200])
        if "decision_id" in decision:
            answer = self.engine.answer_decision(decision["decision_id"], "utf-8", "conf-answer-1")
            self.check("codex answered decision", answer.get("answer_version") == 1, json.dumps(answer)[:200])

        artifact = self.tmp / "attempt-conf-no-task" / "hello.txt"
        artifact.write_text("hello", encoding="utf-8")
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        pub = self.client.tool("publish_artifact", {"run_id": run_id, "attempt_no": attempt_no, "generation": claim["generation"], "owner_token": claim["owner_token"], "idempotency_key": "conf-art1", "name": "hello.txt", "path": str(artifact), "sha256": "0" * 64})
        self.check("artifact hash mismatch rejected", pub.get("error", {}).get("code") == "HASH_MISMATCH", json.dumps(pub)[:200])
        pub2 = self.client.tool("publish_artifact", {"run_id": run_id, "attempt_no": attempt_no, "generation": claim["generation"], "owner_token": claim["owner_token"], "idempotency_key": "conf-art2", "name": "hello.txt", "path": str(artifact), "sha256": digest})
        self.check("artifact with correct hash accepted", "artifact_id" in pub2, json.dumps(pub2)[:200])

        sub = self.client.tool("submit_result", {"run_id": run_id, "attempt_no": attempt_no, "generation": claim["generation"], "owner_token": claim["owner_token"], "idempotency_key": "conf-sub1", "changed_files": [], "untracked_files": [], "worker_tests": [], "artifacts": [{"name": "hello.txt", "path": str(artifact), "sha256": digest}]})
        self.check("submit accepted with manifest_hash", "manifest_hash" in sub, json.dumps(sub)[:200])
        resub = self.client.tool("submit_result", {"run_id": run_id, "attempt_no": attempt_no, "generation": claim["generation"], "owner_token": claim["owner_token"], "idempotency_key": "conf-sub1", "changed_files": [], "untracked_files": [], "worker_tests": [], "artifacts": [{"name": "hello.txt", "path": str(artifact), "sha256": digest}]})
        self.check("submit idempotent replay", resub == sub, json.dumps(resub)[:200])

        after = self.client.tool("checkpoint", {"run_id": run_id, "attempt_no": attempt_no, "generation": claim["generation"], "owner_token": claim["owner_token"], "idempotency_key": "conf-after", "checkpoint_json": {"x": 1}})
        self.check("terminal write rejected", after.get("error", {}).get("code") == "TERMINAL_REJECTED", json.dumps(after)[:200])

    def report(self) -> int:
        print(f"\npassed: {len(self.passed)}  failed: {len(self.failed)}")
        for name in self.passed:
            print(f"  PASS  {name}")
        for name, detail in self.failed:
            print(f"  FAIL  {name}: {detail}")
        return 1 if self.failed else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker-cmd", required=True)
    parser.add_argument("--worker-id", default="qoder")
    args = parser.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="conformance-"))
    db_path = tmp / "state.db"
    engine = OrchestrationEngine(db_path)
    cwd = str(REPO_ROOT)
    env = {"ORCHESTRATION_DB": str(db_path), "PYTHONPATH": cwd}
    client = WorkerClient(args.worker_cmd, cwd, env)
    try:
        suite = ConformanceSuite(client, engine, tmp)
        suite.run(args.worker_id)
        return suite.report()
    finally:
        client.close()
        engine.close()


if __name__ == "__main__":
    raise SystemExit(main())
