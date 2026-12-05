"""Start the orchestration MCP stdio server."""

from __future__ import annotations

import sys

from orchestration_mcp.core import OrchestrationEngine
from orchestration_mcp.db import PROTOCOL_VERSION, SCHEMA_VERSION
from orchestration_mcp.server import serve_stdio


def main() -> int:
    engine = OrchestrationEngine()
    print(
        f"orchestration-mcp server started, protocol_version={PROTOCOL_VERSION}, schema_version={SCHEMA_VERSION}",
        file=sys.stderr,
        flush=True,
    )
    try:
        serve_stdio(engine)
    finally:
        engine.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
