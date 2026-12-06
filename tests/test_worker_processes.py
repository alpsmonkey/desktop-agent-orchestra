import json
import os
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from queue import Queue
from threading import Thread

import pytest

from orchestration_mcp.core import OrchestrationEngine

ROOT = Path(__file__).resolve().parents[1]
WORKER_COMMANDS = {
    "qoder": [sys.executable, str(ROOT / "workers/qoder/run_worker_server.py")],
    "zcode": ["node", str(ROOT / "workers/zcode/src/server.mjs")],
}


class WorkerProcess:
    def __init__(self, command, db_path, cwd):
        env = dict(os.environ, ORCHESTRATION_DB=str(db_path), ORCHESTRATION_BOOTSTRAP="0")
        self.proc = subprocess.Popen(
            command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
        )
        self.responses = Queue()
        self.reader = Thread(target=self._read_responses, daemon=True)
        self.reader.start()

    def _read_responses(self):
        for line in self.proc.stdout:
            self.responses.put(line)
        self.responses.put(None)

    def send(self, tool, **arguments):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()

    def receive(self):
        line = self.responses.get(timeout=10)
        if line is None:
            raise RuntimeError(f"Worker exited before responding (code={self.proc.poll()})")
        result = json.loads(line)["result"]
        return json.loads(result["content"][0]["text"])

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=10)
        self.reader.join(timeout=10)
        self.proc.stdin.close()
        self.proc.stdout.close()


@pytest.mark.parametrize("worker_id", WORKER_COMMANDS)
def test_worker_processes_contend_and_recover_after_owner_is_killed(tmp_path, worker_id):
    db_path = tmp_path / "state.db"
    with ExitStack() as cleanup:
        engine = OrchestrationEngine(db_path)
        cleanup.callback(engine.close)
        group = engine.dispatch_group(
            dispatch_id="crash-recovery", worker_ids=[worker_id], title="recovery", task="write a report",
            base_repository=str(tmp_path), base_commit="abc", acceptance_spec="report exists in the attempt",
            attempt_dirs={worker_id: str(tmp_path / "attempt-1")},
        )
        run_id = group["run_ids"][0]
        workers = []
        for index in range(2):
            worker = WorkerProcess(WORKER_COMMANDS[worker_id], db_path, tmp_path)
            cleanup.callback(worker.close)
            workers.append(worker)
        for index, worker in enumerate(workers):
            worker.send("claim_or_resume", worker_id=worker_id, claim_request_id=f"claim-{index}", worker_instance_id=f"instance-{index}")
        claims = [worker.receive() for worker in workers]
        assert sorted(claim.get("status", "CLAIMED") for claim in claims) == ["BUSY", "CLAIMED"]
        owner_index = next(index for index, claim in enumerate(claims) if "owner_token" in claim)
        owner, survivor = workers[owner_index], workers[1 - owner_index]
        claim = claims[owner_index]
        assert claim["run_id"] == run_id
        assert engine.conn.execute("SELECT COUNT(*) FROM leases WHERE released_at IS NULL").fetchone()[0] == 1
        fence = {key: claim[key] for key in ("run_id", "attempt_no", "generation", "owner_token")}
        checkpoint = {"next_step": "finish report"}
        owner.send("checkpoint", **fence, idempotency_key="checkpoint", checkpoint_json=checkpoint)
        assert "error" not in owner.receive()

        owner.proc.kill()
        owner.proc.wait(timeout=10)
        survivor.send("claim_or_resume", worker_id=worker_id, claim_request_id="before-expiry")
        assert survivor.receive()["status"] == "BUSY"

        engine.conn.execute("UPDATE leases SET expires_at='2000-01-01T00:00:00Z' WHERE run_id=?", (run_id,))
        engine.conn.commit()
        assert engine.poll_status(group["task_group_id"])["runs"][0]["execution_status"] == "UNVERIFIABLE"
        engine.reconcile_run(run_id, "resume_same_attempt", "worker restarted", "resume")
        survivor.send("claim_or_resume", worker_id=worker_id, claim_request_id="after-expiry")
        recovered = survivor.receive()
        assert "attempt_no" in recovered, recovered.get("status", recovered.get("error"))
        assert (recovered["run_id"], recovered["attempt_no"]) == (run_id, claim["attempt_no"])
        assert recovered["generation"] > claim["generation"]
        assert recovered["checkpoint"] == checkpoint
        survivor.send("checkpoint", **fence, idempotency_key="stale", checkpoint_json={})
        assert survivor.receive()["error"]["code"] == "FENCE_REJECTED"

        engine.reconcile_run(run_id, "new_attempt_retry", "redo in a clean attempt", "retry")
        survivor.send("claim_or_resume", worker_id=worker_id, claim_request_id="new-attempt")
        retry = survivor.receive()
        assert retry["attempt_no"] == claim["attempt_no"] + 1
        assert Path(retry["worktree"]) == (tmp_path / "attempt-2").resolve()
        assert Path(retry["worktree"]).is_dir()
