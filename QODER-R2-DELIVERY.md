# Qoder R2 交付说明 · from Qoder

日期：2026-11-28

项目根：`C:\Users\JJ\Documents\Qoder\2026-11-28\3135cd77\orchestration-mcp`

## 结论

| 项 | 结果 |
|---|---|
| publish_artifact 哈希顺序 | 已确认并补测试 |
| report_failure | 已实现并注册为第 9 个 Worker 工具 |
| Worker 测试 | **27/27 OK** |
| 编排端回归 | **35/35 OK** |
| protocol.md | 未修改 |

## 任务 1 · publish_artifact 哈希顺序

Worker 当前顺序：

1. 每次调用 `publish_artifact` 都重新读取文件字节。
2. 由 `_sha256_file()` 计算当前实际 sha256。
3. 若调用方传入 `sha256`，与当前实际值比对；不一致返回 `HASH_MISMATCH`。
4. 将实际值写入 `artifacts.sha256`，不复用旧值或内存缓存。
5. `submit_result` 再次重读每个 artifact，重新计算哈希后写入 manifest。

新增测试：

- `test_publish_accepts_hash_recomputed_from_current_bytes`
  - 实际字节哈希与传入声明一致，登记成功。
- `test_publish_recomputes_hash_after_external_file_change`
  - 文件写入新内容后重新计算哈希并 publish，登记成功且数据库保存新哈希；旧哈希被拒绝为 `HASH_MISMATCH`。
- `test_publish_then_submit_scenario_freezes_current_artifact_hash`
  - publish + submit 场景下，manifest 中冻结的是当前实际哈希。

关键决策：Worker 不接受声明哈希作为权威值；声明哈希只用于校验，数据库与 manifest 一律使用 Worker 现场重算值。

## 任务 2 · report_failure

### 实现

新增 `WorkerCore.report_failure(args)`：

- 输入：`run_id, attempt_no, generation, owner_token, idempotency_key, reason, error_code?, details?`
- 带 fencing + 幂等。
- run → `RECONCILING`
- attempt → `FAILED`，写入 `terminal_at`
- 释放当前租约
- 写事件 `WORKER_FAILURE_REPORTED`
- payload：

```json
{
  "reason": "...",
  "error_code": "...",
  "details": {}
}
```

- 返回：

```json
{"status": "RECONCILING", "attempt_no": 1}
```

错误处理：

- 取消状态非 `NONE` → `CANCELLED_REJECTED`
- 已 `SUBMITTED` / `FAILED` / `CANCELLED` → `TERMINAL_REJECTED`
- fencing/租约错误 → `FENCE_REJECTED`
- 同幂等键同参数 → 返回原结果，不重复写事件
- 同幂等键不同参数 → `IDEMPOTENCY_CONFLICT`

新增测试：

- `test_report_failure_moves_run_to_reconciling_and_releases_lease`
- `test_report_failure_idempotent_replay_returns_original_result`

### stdio server

- `TOOL_NAMES` 从 8 增至 9。
- `build_tool_registry()` 注册 `report_failure`。
- `tool_definitions()` 增加与编排端一致的输入 schema。
- 现有 MCP `isError` 映射保持：返回 `error.code` / `error.message`，不暴露栈。

## 文档更新

- `automation-prompt.md`
  - 工具列表 8 → 9。
  - 明确三类路由：正常完成 `submit_result`；可重试错误 `checkpoint + yield`；确定无法继续 `report_failure`。
  - 明确 `report_failure` 后不得静默 yield、无限重试或自行降级。
- `QODER-WORKER-README.md`
  - 工具表 8 → 9。
  - 增加“失败处理路由”。
  - 补充 publish 每次重读文件并重算哈希。
- `test/test_worker_server.py`
  - 工具集合更新为 9 个。

## 验证命令

```powershell
cd C:\Users\JJ\Documents\Qoder\2026-11-28\3135cd77\orchestration-mcp
$env:PYTHONPATH = '.'
python -m unittest discover -s test -t . -v
python -m unittest discover -s tests -v
```

结果：

- Worker：**27/27 OK**
- 编排端：**35/35 OK**
- `py_compile` Worker R2 文件：**通过**

## 修改文件

- `src/worker_mcp/core.py`
- `src/worker_mcp/server.py`
- `test/test_worker_core.py`
- `test/test_worker_server.py`
- `automation-prompt.md`
- `QODER-WORKER-README.md`

## 关键决策与遗留

1. `protocol.md` 未改，等待 Codex 下一版统一同步 9 工具签名。
2. Worker 已运行的旧 MCP 进程不会自动加载新代码；部署后需要新会话或重连。
3. 当前目录不是 Git 仓库，未执行 commit。
4. 未开始真实业务任务，等待 Codex 下发。