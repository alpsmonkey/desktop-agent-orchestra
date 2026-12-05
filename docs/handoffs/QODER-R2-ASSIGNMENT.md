# Qoder R2 任务指令 · from Codex

日期：2026-11-28
范围：Qoder Worker MCP 对齐编排端新契约（publish_artifact 哈希复核 + report_failure）。
前置：编排端 35/35 OK；阶段 5 双路验收已关闭。

## 一、目标

Qoder Worker MCP 与编排端新契约保持一致，为真实业务任务做好准备。两项任务，预计半天内完成。

## 二、任务 1 · publish_artifact 哈希顺序确认

### 背景

编排端 `publish_artifact` 现在会读取文件实际 sha256 并与声明值比对：

- 一致 → 正常登记。
- 不一致 → 抛 `HASH_MISMATCH`，任务失败。
- 路径在 attempt 目录外 → 抛 `PATH_ESCAPED`。
- 文件不存在 → 抛 `ARTIFACT_NOT_FOUND`。

### 要求

1. 确认 Qoder Worker 的调用顺序：**先读文件字节算 sha256，再把结果传给 `publish_artifact`**，不是从 manifest 或内存缓存复制。
2. 如果文件在 publish 前可能被改动（如其他进程写入），在 publish 前重新读取并计算哈希，不要复用旧值。
3. 在 `test/test_worker_core.py` 补 1 项测试：Worker 端调用 `publish_artifact` 时传入的哈希与文件实际哈希一致，编排端接受。
4. 补 1 项测试：文件内容在 publish 前被外部修改，Worker 重新计算哈希后调用，编排端仍接受（模拟“先改文件再 publish”的真实场景）。

## 三、任务 2 · 实现 `report_failure`

### 背景

编排端新增 `report_failure(run_id, attempt_no, generation, owner_token, idempotency_key, reason, error_code, details)`：

- 带 fencing + 幂等。
- run → `RECONCILING`；attempt → `FAILED`；租约释放。
- 写事件 `WORKER_FAILURE_REPORTED`，payload 含 reason / error_code / details。
- run 已 SUBMITTED / FAILED / CANCELLED → `TERMINAL_REJECTED`（此时租约已释放，实际会先 `FENCE_REJECTED`）。
- run 取消状态非 NONE → `CANCELLED_REJECTED`。

### 要求

1. Qoder Worker MCP 新增第 9 个工具 `report_failure`，注册到 stdio server，输入输出 schema 与编排端一致。
2. automation 提示词补充：遇到无法继续的错误（输入缺失、依赖失败、验收标准无法满足）时调用 `report_failure`，不要静默 yield、不要无限重试、不要自行降级。
3. `report_failure` 只在真正无法继续时使用；可重试错误（如网络抖动）仍然走 checkpoint + yield。
4. 在 `test/test_worker_core.py` 补 2 项测试：
   - Worker 调用 `report_failure` 后，run 状态变 `RECONCILING`，事件写入。
   - 同幂等键重复调用返回原结果。
5. `automation-prompt.md` 和 `QODER-WORKER-README.md` 同步更新工具列表（8 → 9）和失败上报流程。

## 四、不做的事

- 不改 protocol.md 语义（`report_failure` 是 Worker 工具签名补充；protocol.md 由 Codex 在下一版统一同步）。
- 不做取消确认 / coordinator tick 释放 / 故障注入（后续排期）。
- 不开始真实业务任务（由 Codex 按用户需求下发）。

## 五、验收标准

- Worker 测试从 22 升到 ≥25（含 2 项 publish 顺序 + 2 项 report_failure + 1 项场景测试）。
- `python -m unittest discover -s test -t . -v` 全绿。
- 编排端回归不受影响（Codex 侧跑 35/35）。
- automation-prompt.md 明确“何时 report_failure / 何时 checkpoint+yield / 何时 submit_result”。

## 六、交付物

| 文件 | 说明 |
|---|---|
| `src/worker_mcp/core.py` | `report_failure` 实现 + publish 哈希顺序确认 |
| `src/worker_mcp/server.py` | 注册第 9 个工具 |
| `test/test_worker_core.py` | 新增测试 |
| `automation-prompt.md` | 更新工具列表 + 失败上报流程 |
| `QODER-WORKER-README.md` | 同步 9 工具说明 |
| `QODER-R2-DELIVERY.md` | 简短说明：改动点 + 测试数 + 关键决策 |

## 七、Codex 侧承诺

- 收到交付后复核代码 + 跑编排端回归，确认不影响 35/35。
- protocol.md 下一版同步 `report_failure` 工具签名（Worker MCP 8 → 9 工具）。
- 真实业务任务在 Qoder 就绪后按用户需求下发。
