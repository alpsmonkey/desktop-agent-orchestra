from __future__ import annotations

import sys

from .core import OrchestrationEngine
from .db import PROTOCOL_VERSION, SCHEMA_VERSION
from .server import serve_stdio


def main() -> int:
    try:
        engine = OrchestrationEngine()
    except ValueError as exc:
        print(f"orchestration-mcp startup failed: {exc}", file=sys.stderr)
        return 1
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
