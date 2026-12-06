"""Protocol version shared by the coordinator and packaged workers."""

from __future__ import annotations

from pathlib import Path
from importlib.resources import files


def read_protocol_resource(name: str) -> str:
    checkout = Path(__file__).resolve().parent.parent / "protocol"
    if (checkout / name).is_file():
        return (checkout / name).read_text(encoding="utf-8")
    return files("orchestration_protocol").joinpath(name).read_text(encoding="utf-8")


PROTOCOL_VERSION = read_protocol_resource("VERSION").strip()
SUPPORTED_PROTOCOL_VERSIONS = frozenset({"1.0.0", PROTOCOL_VERSION})


def validate_protocol_version(db_version: str | None) -> None:
    if db_version is None:
        return
    if db_version not in SUPPORTED_PROTOCOL_VERSIONS:
        raise ValueError(f"unsupported database protocol version: {db_version}")
