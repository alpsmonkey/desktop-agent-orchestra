# Qoder 交付说明 · orchestration-mcp

日期：2026-11-28

项目根：`C:\Users\JJ\Documents\Qoder\2026-11-28\3135cd77\orchestration-mcp`

执行范围：`QODER-ASSIGNMENT.md` 的三项协议层任务。按任务顺序开发，每项先增加回归测试并确认失败，再实现最小修复。

## 交付结果

- 测试：`python -m unittest discover -s tests -v` → **29/29 通过**
- 编译：`python -m py_compile orchestration_mcp/__init__.py orchestration_mcp/core.py orchestration_mcp/db.py orchestration_mcp/server.py run_server.py tests/test_core.py tests/test_server.py` → **通过**
- MCP Server：`python run_server.py` 可通过 stdio 启动，并输出要求的 banner。
- Git：当前目录不是 Git 仓库，因此 assignment 的逐项 commit 未执行；未初始化仓库。

## 任务 1：reconcile_run 状态约束收紧

### 修改文件

- `orchestration_mcp/core.py`
- `tests/test_core.py`

### 实现点

- `SUBMITTED` 仅允许 `cancel`。
- `FAILED` 仅允许 `new_attempt_retry`。
- `CANCELLED` 禁止所有恢复 decision。
- `RECONCILING`、`PENDING`、`READY`、`RUNNING`、`WAITING_CODEX` 允许四种 Codex 恢复 decision。
- 非法转换抛出：

```text
ProtocolError(code="INVALID_TRANSITION")
```

- 非法转换不写 `reconcile_decisions`、不改 WorkerRun、不发布事件。
- `reconcile_run` 结果补充 `execution_status`。
- 同键同 decision 返回原结果；同键不同 decision 返回 `IDEMPOTENCY_CONFLICT`。

### 新增测试

- `test_reconcile_submitted_only_cancel_allowed`
- `test_reconcile_failed_allows_only_new_attempt`
- `test_reconcile_cancelled_run_rejects_all_decisions`
- `test_reconcile_reconciling_run_allows_all_recovery_decisions`
- `test_reconcile_same_idempotency_key_different_decision_conflicts`

## 任务 2：过期租约自动进入 RECONCILING

### 修改文件

- `orchestration_mcp/core.py`
- `tests/test_core.py`
- `README_CN.md`
- `protocol.md`

### 实现点

新增：

```python
OrchestrationEngine.reconcile_expired_leases()
```

行为：

- 扫描未释放且已过期的当前 attempt lease。
- 仅 `RUNNING` / `READY` 转 `RECONCILING`。
- `WAITING_CODEX` 不因租约过期进入失联恢复。
- Attempt 同步进入 `RECONCILING`。
- 每个失联 run 写入 `LEASE_EXPIRED` 事件，payload 包含 run_id、attempt_no、generation 和原 execution_status。
- 返回：

```json
{"reconciled_runs": [], "count": 0}
```

接入点：

- `poll_status()` 每轮先扫描，并新增 `reconciling` 字段。
- `coordinate_next()` 查询前自动扫描，原查询形状不变。

### 新增测试

- `test_active_lease_is_not_reconciled`
- `test_expired_running_lease_enters_reconciling_and_emits_event`
- `test_expired_ready_lease_enters_reconciling`
- `test_expired_waiting_codex_lease_remains_waiting`

## 任务 3：stdio MCP Server 与工具注册

### 修改文件

- 新增 `orchestration_mcp/server.py`
- 新增 `run_server.py`
- 新增 `tests/test_server.py`
- 更新 `README_CN.md`
- 更新 `protocol.md`

### 实现点

- 使用 Python stdlib JSON-RPC，不新增外部 MCP SDK 依赖。
- stdout 仅输出 JSON-RPC；banner 写 stderr。
- 注册 8 个 Codex 编排工具：
  - `dispatch_group`
  - `poll_status`
  - `answer_decision`
  - `cancel_group`
  - `coordinate_next`
  - `submit_verification`
  - `reconcile_run`
  - `get_artifacts`
- 支持 MCP 方法：
  - `initialize`
  - `tools/list`
  - `tools/call`
  - `notifications/*`
- `ProtocolError` 映射为 MCP tool result：
  - `isError: true`
  - 文本内容包含 `error.code` 和 `error.message`
  - 不返回异常栈。
- 数据库路径优先级：`ORCHESTRATION_DB` → `%USERPROFILE%\.orchestration\state.db`。
- Server 初始化复用 `ensure_server_secret()`，权威 secret 位于 `schema_meta.server_secret`，并同步兼容镜像。

### 新增测试

- `test_all_orchestration_tools_are_registered`
- `test_tool_definitions_match_registry`
- `test_initialize_and_tools_list`
- `test_dispatch_tool_returns_mcp_text_result`
- `test_protocol_error_maps_to_mcp_error_without_stack`
- `test_stdio_server_starts_and_prints_banner`

## Codex 挂载示例

```json
{
  "mcpServers": {
    "orchestration": {
      "command": "python",
      "args": ["run_server.py"],
      "cwd": "C:\\Users\\JJ\\Documents\\Qoder\\2026-11-28\\3135cd77\\orchestration-mcp",
      "env": {
        "PYTHONPATH": ".",
        "ORCHESTRATION_DB": "C:\\Users\\JJ\\.orchestration\\state.db"
      }
    }
  }
}
```

## 验证命令

```powershell
cd C:\Users\JJ\Documents\Qoder\2026-11-28\3135cd77\orchestration-mcp
$env:PYTHONPATH = '.'
python -m unittest discover -s tests -v
python -m py_compile orchestration_mcp/__init__.py orchestration_mcp/core.py orchestration_mcp/db.py orchestration_mcp/server.py run_server.py tests/test_core.py tests/test_server.py
python run_server.py
```

## 未纳入本轮

按 assignment 边界，未实现 Worker MCP 生产代码，也未处理产物完整性复核、失败上报、取消确认和 coordinator tick release。这些属于后续阶段。
