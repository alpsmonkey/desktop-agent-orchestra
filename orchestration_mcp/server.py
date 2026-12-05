"""Stdio MCP server exposing the Codex-side orchestration tools."""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from .core import OrchestrationEngine, ProtocolError
from .db import PROTOCOL_VERSION, SCHEMA_VERSION


MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "orchestration-mcp"
TOOL_NAMES = (
    "dispatch_group",
    "poll_status",
    "answer_decision",
    "cancel_group",
    "coordinate_next",
    "submit_verification",
    "reconcile_run",
    "get_artifacts",
)


def build_tool_registry(engine: OrchestrationEngine) -> dict[str, Any]:
    return {name: getattr(engine, name) for name in TOOL_NAMES}


def tool_definitions() -> list[dict[str, Any]]:
    schemas = {
        "dispatch_group": {
            "description": "创建 TaskGroup 和多个 WorkerRun，并以 dispatch_id 保证幂等。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "dispatch_id": {"type": "string"},
                    "worker_ids": {"type": "array", "items": {"type": "string"}},
                    "title": {"type": "string"},
                    "task": {"type": "string"},
                    "base_repository": {"type": "string"},
                    "base_commit": {"type": "string"},
                    "acceptance_spec": {"type": "string"},
                    "attempt_dirs": {"type": "object", "additionalProperties": {"type": "string"}},
                    "hard_deadline_at": {"type": ["string", "null"]},
                    "queue_deadline_at": {"type": ["string", "null"]},
                },
                "required": [
                    "dispatch_id",
                    "worker_ids",
                    "title",
                    "task",
                    "base_repository",
                    "base_commit",
                    "acceptance_spec",
                    "attempt_dirs",
                ],
            },
        },
        "poll_status": {
            "description": "读取任务组事件、运行状态、待决策项、验收记录和失联恢复列表。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task_group_id": {"type": "string"},
                    "after_seq": {"type": "integer", "default": 0},
                    "timeout_ms": {"type": "integer", "default": 0},
                },
                "required": ["task_group_id"],
            },
        },
        "answer_decision": {
            "description": "由 Codex 回答 Worker 决策或审批请求。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "decision_id": {"type": "string"},
                    "answer": {"type": "string"},
                    "idempotency_key": {"type": "string"},
                },
                "required": ["decision_id", "answer", "idempotency_key"],
            },
        },
        "cancel_group": {
            "description": "请求取消任务组或单个 WorkerRun；只记录取消意图，不伪称已停止。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task_group_id": {"type": "string"},
                    "run_id": {"type": ["string", "null"]},
                },
                "required": ["task_group_id"],
            },
        },
        "coordinate_next": {
            "description": "领取协调租约并返回待决策、待验证、RECONCILING 和可重试事项。",
            "inputSchema": {
                "type": "object",
                "properties": {"coordinator_tick_id": {"type": "string"}},
                "required": ["coordinator_tick_id"],
            },
        },
        "submit_verification": {
            "description": "提交 Codex 独立验证证据和结论。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "attempt_no": {"type": "integer"},
                    "verdict": {"type": "string", "enum": ["PASSED", "FAILED", "RUNNING"]},
                    "command": {"type": "string"},
                    "exit_code": {"type": ["integer", "null"]},
                    "idempotency_key": {"type": "string"},
                    "environment": {"type": ["string", "null"]},
                    "log_summary": {"type": ["string", "null"]},
                },
                "required": ["run_id", "attempt_no", "verdict", "command", "exit_code", "idempotency_key"],
            },
        },
        "reconcile_run": {
            "description": "失联恢复决策：同 attempt 恢复、新 attempt 重试、标记失败或取消。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "decision": {
                        "type": "string",
                        "enum": ["resume_same_attempt", "new_attempt_retry", "mark_failed", "cancel"],
                    },
                    "reason": {"type": "string"},
                    "idempotency_key": {"type": "string"},
                },
                "required": ["run_id", "decision", "reason", "idempotency_key"],
            },
        },
        "get_artifacts": {
            "description": "读取 Worker 发布的产物清单和哈希。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "attempt_no": {"type": ["integer", "null"]},
                },
                "required": ["run_id"],
            },
        },
    }
    return [
        {"name": name, "description": schemas[name]["description"], "inputSchema": schemas[name]["inputSchema"]}
        for name in TOOL_NAMES
    ]


def _text_content(payload: Any) -> list[dict[str, str]]:
    return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]


def _tool_error(exc: ProtocolError) -> dict[str, Any]:
    error: dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.recovery is not None:
        error["recovery"] = exc.recovery
    return {
        "content": _text_content({"error": error}),
        "isError": True,
    }


def _jsonrpc_error(request_id: Any, code: int, message: str, data: dict[str, str] | None = None) -> dict[str, Any]:
    error = {"code": code, "message": message}
    if data:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def dispatch_tool(engine: OrchestrationEngine, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    registry = build_tool_registry(engine)
    if name not in registry:
        return _tool_error(ProtocolError("TOOL_NOT_FOUND", f"unknown tool={name}"))
    if not isinstance(arguments, dict):
        return _tool_error(ProtocolError("INVALID_ARGUMENTS", "arguments must be an object"))
    try:
        result = registry[name](**arguments)
        return {"content": _text_content(result)}
    except ProtocolError as exc:
        return _tool_error(exc)
    except Exception:
        return _tool_error(ProtocolError("INTERNAL_ERROR", "unexpected orchestration server failure"))


def handle_request(engine: OrchestrationEngine, request: dict[str, Any]) -> dict[str, Any] | None:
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
                },
            }
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"tools": tool_definitions()},
            }
        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str):
                raise ProtocolError("INVALID_ARGUMENTS", "tools/call params.name is required")
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": dispatch_tool(engine, tool_name, arguments),
            }
        return _jsonrpc_error(request_id, -32601, "Method not found")
    except ProtocolError as exc:
        return _jsonrpc_error(
            request_id,
            -32602,
            exc.message,
            {"code": exc.code, "message": exc.message},
        )


def serve_stdio(
    engine: OrchestrationEngine,
    input_stream: TextIO | None = None,
    output_stream: TextIO | None = None,
) -> None:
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
            response = handle_request(engine, request if isinstance(request, dict) else {})
        except json.JSONDecodeError:
            response = _jsonrpc_error(request_id, -32700, "Parse error")
        except Exception:
            response = _jsonrpc_error(request_id, -32603, "Internal error")
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()
