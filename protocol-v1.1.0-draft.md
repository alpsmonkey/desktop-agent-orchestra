# 桌面 Agent 编排协议 · v1.1.0 候选改进（草案）

> protocol_version（候选）: 1.1.0 · schema_version（候选）: 2
> 状态: **草案，未生效**。`protocol.md` v1.0.0（schema_version 1）仍为当前冻结协议。
> 来源: 借鉴 stablyai/orca 的 settlement / liveness / mutation-recovery / blocking-decision 设计。
> 变更流程: Codex 集中裁定 → 编排端实现 + 测试 → 下发 ZCode/Qoder Worker R3 升级指令 → 双方验收后统一升版。

## 1. Settlement 双重确认（优先级 1 · 建议采纳）

**动机**: Worker 调用 `submit_result` 或 `publish_artifact` 后，响应可能因 GUI 进程重启、automation 超时、JSON-RPC 传输中断而丢失。当前 Worker 只能靠幂等键重发来恢复；如果重发时 generation/token 已被回收，Worker 无法区分「服务端已落库成功」和「服务端从未收到」。

**语义变更**:
- 服务端在 `submit_result` / `publish_artifact` 的同一事务内完成写入后，事务提交前回读一次目标记录（artifact row / manifest row），确认主键与关键哈希字段一致。
- 回读不一致时视为服务端内部错误，返回 `SETTLEMENT_VERIFY_FAILED`， Worker 应将此视为 outcome unknown 并走重发或上报流程。
- 回读一致时返回正常结果（现有返回值不变）。
- 不改变 attempt 状态机；settlement 确认是服务端内部校验层，不是新的 Worker 状态。

**影响范围**:
- 编排端: `submit_result`、`publish_artifact` 两个工具的实现增加事务内回读。
- Worker 侧: **无需改动**。Worker 现有幂等重发逻辑仍然有效。
- 新错误码: `SETTLEMENT_VERIFY_FAILED`。

## 2. Liveness 三态（优先级 2 · 建议采纳）

**动机**: 当前租约过期直接将 attempt 置入 `RECONCILING`，Codex 无法区分「Worker 确实退出」和「轮询周期长导致暂时联系不上」。借鉴 Orca 的 `live / unverifiable / exited` 三态：联系丢失永远不等于退出。

**语义变更**:
- 引入租约过期后的中间态 `UNVERIFIABLE`（attempt 级，不新增 TaskGroup 状态）。
- 租约过期 → `UNVERIFIABLE`；Codex 通过 `poll_status` 观察到此状态后可等待一个宽限期（默认 `unverifiable_grace_ms = 300000`，存于 `schema_meta`）。
- 宽限期内 Worker 重新 `claim_or_resume` → 回到 `RUNNING`（新 generation）。
- 宽限期到期且仍无活动 → Codex 调用 `reconcile_run` 进入 `RECONCILING`（resume_same_attempt / new_attempt_retry / mark_failed / cancel）。
- TaskGroup 级状态机不变。

**影响范围**:
- 编排端: 状态机新增 `UNVERIFIABLE`；`schema_meta` 新增 `unverifiable_grace_ms` 键。
- Worker 侧: **无需改动**。Worker 现有的 claim_or_resume 自动恢复逻辑天然覆盖此场景。
- 新状态: `UNVERIFIABLE`（attempt.execution_status 可选值）。

## 3. Mutation recovery 命令化（优先级 3 · 建议采纳）

**动机**: Worker 收到 `FENCE_REJECTED` 或 `SETTLEMENT_VERIFY_FAILED` 时，当前只有错误码，需要 Worker 自行推断恢复步骤。借鉴 Orca：失败响应中直接返回可执行的恢复命令片段，减少 Worker 端猜测和反复试错。

**语义变更**:
- `ProtocolError` 响应体新增可选字段 `recovery`，结构为 `{ "command": "...", "context": { ... } }`。
- `FENCE_REJECTED` → `recovery.command = "claim_or_resume"`，`context` 含 `run_id, attempt_no, reason`。
- `SETTLEMENT_VERIFY_FAILED` → `recovery.command = "resubmit_with_same_idempotency_key"`，`context` 含原 `idempotency_key`。
- `TERMINAL_REJECTED` → `recovery.command = null`，表示不可恢复。
- 其他错误码暂不添加 recovery 字段，保持响应最小化。

**影响范围**:
- 编排端: 错误响应构造逻辑增加 recovery 字段。
- Worker 侧: **可选改动**。Worker 可忽略 recovery 字段并沿用现有逻辑；读取后可更快定位。不影响现有行为。

## 4. Blocking decision gate（优先级 4 · 暂缓，标记为可选扩展）

**动机**: 当前 `request_decision(kind=...)` 的 `WAITING_CODEX` 是软等待；如果 Codex 长时间未答，Worker 只能空转或 yield。借鉴 Orca 的 blocking call：部分决策是硬阻塞，Worker 在等待期间不应消耗租约。

**语义变更（候选）**:
- 新增 `kind = "BLOCKING"`。Worker 调用后服务端自动 `yield` 当前租约（释放 generation），并置 attempt 为 `WAITING_CODEX`。
- Codex `answer_decision` 后，下次 `claim_or_resume` 恢复为 `RUNNING`（新 generation），返回已答复决策。
- 与现有非 blocking decision 的区别：非 blocking 保留租约供 Worker 继续轻量工作；blocking 主动释放租约。

**影响范围**:
- 编排端: `request_decision` 新增 kind 分支 + 自动 yield 事务。
- Worker 侧: **需要改动**（轮询循环中区分 blocking / non-blocking 决策类型）。

**裁定建议**: 暂缓。当前场景下 Codex 响应及时（60s watcher），blocking gate 收益有限；若未来夜间长任务 / 决策响应延迟成为瓶颈再启动。

## 5. 明确不搬的 Orca 设计

| Orca 设计 | 不搬理由 |
|---|---|
| 进程内 mailbox | 我们跨 GUI 进程 + SQLite WAL，持久化队列已覆盖同等语义 |
| Run→Task→Dispatch 三层 | 我们 TaskGroup→Run→Attempt 已满足；多一层增加调度复杂度无实际收益 |
| terminal handle 身份 | 我们用 generation + owner_token 双因素 fencing，安全性更强 |

## 6. 升版检查清单（采纳后执行）

1. Codex 确认采纳范围（1/2/3/4 各自 yes/no）。
2. 编排端实现 + 单测（35/35 基线基础上新增用例）。
3. 编排端 banner 升为 `protocol_version=1.1.0, schema_version=2`。
4. `schema_meta.schema_version` 同步升为 2。
5. 下发 ZCode R3 指令 + Qoder R4 指令（Worker 需适配点以实际裁定为准）。
6. 双方回归通过（ZCode ≥21/21、Qoder ≥27/27 基线 + 新用例）。
7. `protocol.md` 从 v1.0.0 正式升为 v1.1.0，本草案归档。
