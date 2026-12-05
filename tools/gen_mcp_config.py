"""Generate a machine-specific .mcp.json from config.example.json.

Placeholders in config.example.json:
  ${REPO_ROOT} -> this repository's directory
  ${ORCHESTRATION_HOME} -> value of ORCHESTRATION_HOME or ~/.orchestration

Usage:
  python tools/gen_mcp_config.py            # write .mcp.json
  python tools/gen_mcp_config.py --print    # print without writing
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--print", action="store_true")
    args = parser.parse_args()

    home = Path(os.environ.get("ORCHESTRATION_HOME") or Path.home() / ".orchestration").expanduser()
    template = (REPO_ROOT / "config.example.json").read_text(encoding="utf-8")
    root_escaped = str(REPO_ROOT).replace("\\", "\\\\")
    home_escaped = str(home).replace("\\", "\\\\")
    rendered = template.replace("${REPO_ROOT}", root_escaped).replace(
        "${ORCHESTRATION_HOME}", home_escaped
    )
    payload = json.loads(rendered)
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    if args.print:
        print(text, end="")
    else:
        (REPO_ROOT / ".mcp.json").write_text(text, encoding="utf-8")
        print(f"wrote {REPO_ROOT / '.mcp.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
