"""Start the Qoder Worker MCP stdio server."""

from __future__ import annotations

import os
import sys

from qoder_worker_mcp.core import PROTOCOL_VERSION, SCHEMA_VERSION, create_worker_core, open_worker_db
from qoder_worker_mcp.server import serve_stdio


def main() -> int:
    bootstrap = os.environ.get("ORCHESTRATION_BOOTSTRAP") == "1"
    conn = open_worker_db(bootstrap=bootstrap)
    core = create_worker_core(conn)
    print(
        f"qoder-worker-mcp server started, protocol_version={PROTOCOL_VERSION}, schema_version={SCHEMA_VERSION}",
        file=sys.stderr,
        flush=True,
    )
    try:
        serve_stdio(core)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
