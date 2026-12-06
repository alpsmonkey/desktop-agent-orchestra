from __future__ import annotations

import os
import sys

from .core import PROTOCOL_VERSION, SCHEMA_VERSION, ProtocolError, create_worker_core, open_worker_db
from .server import serve_stdio


def main() -> int:
    bootstrap = os.environ.get("ORCHESTRATION_BOOTSTRAP") == "1"
    try:
        conn = open_worker_db(bootstrap=bootstrap)
    except ProtocolError as exc:
        print(f"qoder-worker-mcp startup failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"qoder-worker-mcp server started, protocol_version={PROTOCOL_VERSION}, schema_version={SCHEMA_VERSION}",
        file=sys.stderr,
        flush=True,
    )
    try:
        serve_stdio(create_worker_core(conn))
    finally:
        conn.close()
    return 0
