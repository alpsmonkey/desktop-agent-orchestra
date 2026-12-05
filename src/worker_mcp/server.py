"""Stdio MCP server exposing Qoder's nine Worker operations."""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from ..worker_mcp.core import ProtocolError, WORKER_ID, PROTOCOL_VERSION, SCHEMA_VERSION, WorkerCore


MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "qoder-worker-mcp"
TOOL_NAMES = (
    "claim_or_resume",
    "renew_lease",
    "checkpoint",
    "yield",
    "report_event",
    "request_decision",
    "publish_artifact",
    "submit_result",
    "report_failure",
)


def build_tool_registry(core: WorkerCore) -> dict[str, Any]:
    return {
        "claim_or_resume": core.claim_or_resume,
        "renew_lease": core.renew_lease,
        "checkpoint": core.checkpoint,
        "yield": core.yield_lease,
        "report_event": core.report_event,
        "request_decision": core.request_decision,
        "publish_artifact": core.publish_artifact,
        "submit_result": core.submit_result,
        "report_failure": core.report_failure,
    }


def tool_definitions() -> list[dict[str, Any]]:
    fencing = ["run_id", "attempt_no", "generation", "owner_token", "idempotency_key"]
    properties = {
        "run_id": {"type": "string"},
        "attempt_no": {"type": "integer"},
        "generation": {"type": "integer"},
        "owner_token": {"type": "string"},
        "idempotency_key": {"type": "string"},
    }
    schemas = {
        "claim_or_resume": {
            "description": "原子领取 Qoder 任务或恢复上一轮检查点。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "worker_id": {"type": "string", "const": WORKER_ID},
                    "claim_request_id": {"type": "string"},
                    "worker_instance_id": {"type": "string"},
                },
                "required": ["worker_id", "claim_request_id"],
            },
        },
        "renew_lease": {
            "description": "显式续租；单次最多延长 schema_meta.lease_ttl_ms。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    **properties,
                    "extend_ms": {"type": "integer", "minimum": 1},
                },
                "required": fencing,
            },
        },
        "checkpoint": {
            "description": "保存跨 automation 轮次的检查点。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    **properties,
                    "checkpoint_json": {"type": "object"},
                },
                "required": fencing,
            },
        },
        "yield": {
            "description": "在安全点释放租约并结束本轮。",
            "inputSchema": {
                "type": "object",
                "properties": properties,
                "required": fencing,
            },
        },
        "report_event": {
            "description": "上报进度事件。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    **properties,
                    "type": {"type": "string"},
                    "payload": {"type": "object"},
                },
                "required": fencing,
            },
        },
        "request_decision": {
            "description": "非阻塞提交问题或审批，返回 decision_id。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    **properties,
                    "kind": {"type": "string", "enum": ["QUESTION", "APPROVAL"]},
                    "question": {"type": "string"},
                    "context": {"type": "object"},
                    "action": {"type": "object"},
                    "input_hash": {"type": "string"},
                },
                "required": [*fencing, "question"],
            },
        },
        "publish_artifact": {
            "description": "校验 attempt 目录、实际哈希并登记产物。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    **properties,
                    "name": {"type": "string"},
                    "path": {"type": "string"},
                    "sha256": {"type": "string"},
                },
                "required": [*fencing, "name", "path"],
            },
        },
        "submit_result": {
            "description": "冻结候选结果并进入 SUBMITTED；不表示 Codex 已验收。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    **properties,
                    "changed_files": {"type": "array", "items": {"type": "string"}},
                    "untracked_files": {"type": "array", "items": {"type": "string"}},
                    "worker_tests": {"type": "array"},
                    "artifacts": {"type": "array"},
                },
                "required": fencing,
            },
        },
        "report_failure": {
            "description": "报告无法继续执行的故障；run 进入 RECONCILING，attempt 进入 FAILED 并释放租约。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    **properties,
                    "reason": {"type": "string"},
                    "error_code": {"type": "string", "default": "WORKER_FAILURE"},
                    "details": {"type": "object"},
                },
                "required": [*fencing, "reason"],
            },
        },
    }
    return [
        {"name": name, "description": schemas[name]["description"], "inputSchema": schemas[name]["inputSchema"]}
        for name in TOOL_NAMES
    ]


def _text_content(payload: Any) -> list[dict[str, str]]:
    return [{"type": "text", "text": json.dumps(payload, ensure_ascii=True)}]


def _tool_error(exc: ProtocolError) -> dict[str, Any]:
    return {
        "content": _text_content({"error": {"code": exc.code, "message": exc.message}}),
        "isError": True,
    }


def _jsonrpc_error(request_id: Any, code: int, message: str, data: dict[str, str] | None = None) -> dict[str, Any]:
    error = {"code": code, "message": message}
    if data:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def dispatch_tool(core: WorkerCore, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    registry = build_tool_registry(core)
    if name not in registry:
        return _tool_error(ProtocolError("TOOL_NOT_FOUND", f"unknown worker tool={name}"))
    if not isinstance(arguments, dict):
        return _tool_error(ProtocolError("INVALID_ARGUMENTS", "arguments must be an object"))
    try:
        return {"content": _text_content(registry[name](arguments))}
    except ProtocolError as exc:
        return _tool_error(exc)
    except Exception as exc:
        return _tool_error(ProtocolError("INTERNAL_ERROR", f"{type(exc).__name__}"))


def handle_request(core: WorkerCore, request: dict[str, Any]) -> dict[str, Any] | None:
    request_id = request.get("id")
    method = request.get("method")
    params = request.get("params") or {}
    if isinstance(method, str) and method.startswith("notifications/"):
        return None
    if not isinstance(method, str) or not method:
        return _jsonrpc_error(request_id, -32600, "Invalid request")
    try:
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": PROTOCOL_VERSION},
                    "worker_id": WORKER_ID,
                    "protocol_version": PROTOCOL_VERSION,
                    "schema_version": SCHEMA_VERSION,
                },
            }
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": tool_definitions()}}
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(name, str):
                raise ProtocolError("INVALID_ARGUMENTS", "tools/call params.name is required")
            return {"jsonrpc": "2.0", "id": request_id, "result": dispatch_tool(core, name, arguments)}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}
        return _jsonrpc_error(request_id, -32601, "Method not found")
    except ProtocolError as exc:
        return _jsonrpc_error(request_id, -32602, exc.message, {"code": exc.code, "message": exc.message})


def serve_stdio(core: WorkerCore, input_stream: TextIO | None = None, output_stream: TextIO | None = None) -> None:
    stdin = input_stream or sys.stdin
    stdout = output_stream or sys.stdout
    while True:
        line = stdin.readline()
        if not line:
            return
        line = line.strip()
        if not line:
            continue
        request_id = None
        try:
            request = json.loads(line)
            if isinstance(request, dict):
                request_id = request.get("id")
            response = handle_request(core, request if isinstance(request, dict) else {})
        except json.JSONDecodeError:
            response = _jsonrpc_error(request_id, -32700, "Parse error")
        except Exception:
            response = _jsonrpc_error(request_id, -32603, "Internal error")
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=True) + "\n")
            stdout.flush()
