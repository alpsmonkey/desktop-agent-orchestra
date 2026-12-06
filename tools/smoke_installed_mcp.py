"""Exercise installed MCP launchers from a temporary directory."""

import json
import os
import shutil
import sqlite3
import subprocess
import sysconfig
import tempfile
from pathlib import Path


def main() -> None:
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
    scripts = sysconfig.get_path("scripts")
    with tempfile.TemporaryDirectory(prefix="orchestra-install-") as directory:
        db_path = Path(directory) / "state.db"
        env = dict(os.environ, ORCHESTRATION_DB=str(db_path), ORCHESTRATION_BOOTSTRAP="0")
        env.pop("PYTHONPATH", None)
        for command in ("orchestration-server", "qoder-worker-server"):
            executable = shutil.which(command, path=scripts)
            if not executable:
                raise RuntimeError(f"{command} is missing in {scripts}")
            result = subprocess.run(
                [executable], cwd=directory, env=env, input=request, text=True, encoding="utf-8",
                capture_output=True, timeout=15,
            )
            if result.returncode:
                raise RuntimeError(f"{command} failed: {result.stderr}")
            response = json.loads(result.stdout)["result"]
            if response["serverInfo"]["version"] != "1.1.0":
                raise RuntimeError(f"Unexpected server version from {command}: {response['serverInfo']}")
            print(f"{command} MCP initialize passed")
        with sqlite3.connect(db_path) as conn:
            guide = conn.execute("SELECT value FROM schema_meta WHERE key='worker_guide'").fetchone()
        conn.close()
        if not guide or not guide[0].strip():
            raise RuntimeError("Installed coordinator did not load the worker guide")


if __name__ == "__main__":
    main()
