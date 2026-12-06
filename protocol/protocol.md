# 桌面 Agent 编排协议 · protocol.md

> protocol_version: 1.1.0 · schema_version: 1
> 权威状态：本机 SQLite（WAL）
> 角色：Codex 编排 MCP（服务端）+ 各 GUI Worker MCP（客户端）

## 1. 状态机

### Attempt execution_status

```
PENDING → RUNNING → WAITING_CODEX → READY → RUNNING
RUNNING / READY / WAITING_CODEX → SUBMITTED
任意非终态 → FAILED | CANCELLED | RECONCILING
SUBMITTED / FAILED / CANCELLED 为终态，不可覆盖。
```

### WorkerRun execution_status（与 attempt 分层）

```
PENDING → RUNNING → ... → SUBMITTED | FAILED
attempt FAILED ≠ run FAILED；只有 Codex 决定不再重试时，run 才进 FAILED。
```

### Verification

```
NOT_STARTED → RUNNING → PASSED | FAILED
```

### Cancellation

```
NONE → REQUESTED → CONFIRMED | UNCONFIRMED
```

### TaskGroup

```
ACTIVE → VERIFYING → SUCCEEDED | FAILED
ACTIVE / VERIFYING → CANCELLING → CANCELLED | UNCONFIRMED
ACTIVE → RECONCILING → ACTIVE | FAILED | CANCELLED
```

## 2. 所有权与 fencing

- 每次 `claim_or_resume` 在同一事务中原子创建新 `generation`。
- `owner_token = sha256(f"{run_id}:{attempt_no}:{claim_request_id}:{server_secret}")`，服务端只存哈希。
- 响应丢失后，相同 `claim_request_id` 重发可恢复同一授权（服务端重新派生 token 验证哈希）。
- 除 `claim_or_resume` 外，所有写工具必须携带 `run_id, attempt_no, generation, owner_token, idempotency_key`。
- 服务端验证：generation 匹配当前租约 + token 哈希匹配 + 租约未过期未释放。任一失败 → `FENCE_REJECTED`。
- 带 fencing 的写操作成功时隐式续租：`expires_at = max(current_expiry, now) + lease_ttl_ms`，`last_progress_at = now`。显式 `renew_lease` 仍保留。
- `yield` 释放租约；下一轮 `claim_or_resume` 创建新 generation。
- 答案绑定 `decision_id + run_id + attempt_no + input_hash`，不绑定领取时 generation。新 generation 经授权后可消费。

## 3. 工具签名

### 编排 MCP（Codex 侧，8 工具）

| 工具 | 输入 | 输出 |
|---|---|---|
| `dispatch_group` | `dispatch_id, worker_ids[], title, task, base_repository, base_commit, acceptance_spec, hard_deadline_at, queue_deadline_at, attempt_dirs{worker_id: dir}` | `task_group_id, run_ids[]` |
| `poll_status` | `task_group_id, after_seq?, timeout_ms?` | `events[], runs[], decisions[], verification[], timedOut, protocol_version, schema_version` |
| `answer_decision` | `decision_id, answer, idempotency_key` | `decision_id, answer_version` |
| `cancel_group` | `task_group_id, run_id?` | `cancellation_status` |
| `coordinate_next` | `coordinator_tick_id` | `pending_decisions[], pending_verifications[], reconciling[], retryable_failures[]` |
| `submit_verification` | `run_id, attempt_no, verdict, command, exit_code, environment?, log_summary?, idempotency_key` | `verification_id` |
| `reconcile_run` | `run_id, decision, reason, idempotency_key` | `attempt_no, execution_status`（decision: resume_same_attempt / new_attempt_retry / mark_failed / cancel） |
| `get_artifacts` | `run_id, attempt_no?` | `artifacts[]` |

### Worker MCP（各 GUI 自行实现，9 工具）

| 工具 | 输入 | 输出 |
|---|---|---|
| `claim_or_resume` | `worker_id, claim_request_id, worker_instance_id?` | `{run_id, attempt_no, generation, owner_token, lease_expires_at, execution_status, task, worktree, artifact_dir, checkpoint, pending_decisions[], context_policy, guide?, guide_version?}` 或 `{status: NO_TASK\|BUSY\|RECONCILING}` |
| `renew_lease` | `run_id, attempt_no, generation, owner_token, idempotency_key, extend_ms?` | `lease_expires_at`（仅有效所有者可续租；单次上限为 lease_ttl_ms） |
| `checkpoint` | `run_id, attempt_no, generation, owner_token, idempotency_key, checkpoint_json` | void |
| `yield` | `run_id, attempt_no, generation, owner_token, idempotency_key` | void（释放租约） |
| `report_event` | `run_id, attempt_no, generation, owner_token, idempotency_key, type, payload` | `seq` |
| `request_decision` | `run_id, attempt_no, generation, owner_token, idempotency_key, kind, question, context?, action?, input_hash` | `decision_id` |
| `publish_artifact` | `run_id, attempt_no, generation, owner_token, idempotency_key, name, path, sha256?` | `artifact_id, sha256` |
| `submit_result` | `run_id, attempt_no, generation, owner_token, idempotency_key, changed_files[], untracked_files[], worker_tests[], artifacts[]` | `manifest_hash` |
| `report_failure` | `run_id, attempt_no, generation, owner_token, idempotency_key, reason, error_code?, details?` | `{"status": "RECONCILING", "attempt_no": N}` |

## 4. 关键事务条件

编排端在写入新任务组前准备各 Worker 的 attempt 目录。目录不存在时创建空目录，路径不可用时返回 `MISSING_ATTEMPT_DIR`。需要项目源码的任务须先由调用方准备工作树。创建新 attempt 重试时也会准备目录。

发布和提交都校验产物解析后的实际路径、文件类型和内容哈希。发布身份由 `(run_id, attempt_no, name)` 决定。同名同哈希返回原记录，同名不同哈希返回 `ARTIFACT_CONFLICT`。提交中引用已发布的同名产物时，内容须与登记的哈希一致。

| 操作 | 条件 | 失败错误码 |
|---|---|---|
| 领取 | run PENDING / READY / WAITING_CODEX 且无活跃租约 | `NO_CLAIMABLE` / `BUSY` |
| 续跑 | run READY 且已答复决策存在 | `NO_CLAIMABLE` |
| 写状态 | 当前租约 generation/token 匹配且未过期；成功后隐式续租 | `FENCE_REJECTED` |
| 提交结果 | execution_status 非 SUBMITTED/FAILED/CANCELLED | `TERMINAL_REJECTED` |
| 提交验证 | cancellation_status == NONE 且 TaskGroup 未 CANCELLING | `CANCELLED_REJECTED` |
| 取消 | 状态允许（非已终态） | `ALREADY_TERMINAL` |
| 决策 | 幂等键唯一；同键同内容返回原记录，异内容冲突 | `IDEMPOTENCY_CONFLICT` |

幂等冲突判定：同 `(actor, operation, idempotency_key)` 读取 `idempotency_records.result_json` 中的 `_content_hash` 字段。与本次请求内容哈希一致 → 返回原结果；不一致 → `IDEMPOTENCY_CONFLICT`。请求哈希统一包在 `result_json` 内，不设独立 `request_hash` 列。

## 5. 协议缺口闭合（评审 6 项）

1. **跨 generation 答案继承**：答案按 attempt_no 绑定，claim_or_resume 返回当前 attempt 的已答复决策。
2. **领取响应丢失**：claim_request_id 幂等重发恢复同一 token（服务端派生验证）。
3. **候选固化**：submit_result 记录所有文件 sha256；verify 前重新哈希校验，检测提交后篡改。
4. **取消成功条件**：submit_verification 在同一事务中检查 `cancellation_status == NONE` 且 `TaskGroup.status NOT IN ('CANCELLING','CANCELLED','UNCONFIRMED')`。
5. **失败分层**：attempt FAILED ≠ run FAILED；仅 Codex `reconcile_run(mark_failed)` 使 run 进终态。
6. **协调边界**：coordinate_next 领取租约并返回待办，不替代模型推理；Codex 通过 answer_decision / submit_verification / reconcile_run 提交。

## 6. 数据库路径约定

数据库路径按以下优先级解析：`ORCHESTRATION_DB` 环境变量 → 默认 `%USERPROFILE%\.orchestration\state.db`。`dispatch_group` 响应同时下发 `orchestration_db` 绝对路径作为运行时提示；实际连接以环境变量或默认绝对路径为准，不依赖各 GUI 项目根。

时限默认值存放于 `schema_meta` 表（key: `lease_ttl_ms` / `attempt_budget_ms` / `poll_interval_ms`，value 为毫秒数字符串），由编排端初始化时写入。Worker MCP 启动时读取；缺失时使用内置默认值并记录警告。Worker 不修改这些键。

编排端和 Worker 从 `protocol/VERSION` 读取当前协议版本。Worker 启动时接受 schema 1 中的协议 `1.0.0`、`1.1.0`，以及未登记协议版本的旧库。未知协议版本返回 `PROTOCOL_INCOMPATIBLE`，schema 不匹配返回 `SCHEMA_INCOMPATIBLE`，库未初始化返回 `DB_NOT_INITIALIZED`。编排端启动时更新受支持的旧库版本和指南，遇到未知版本时退出。正式数据库由编排端初始化。

`server_secret` 权威位置：`schema_meta` 表 key=`server_secret`（ZCode 首次连接已写入 64 位十六进制）。`server_secrets` 表是编排端兼容镜像，由 `ensure_server_secret()` 同步；Worker MCP 一律读 `schema_meta.server_secret` 派生 `owner_token`。

三个 Worker MCP 连接同一数据库文件，遵循只读自身运行 + 写入允许表的原则。迁移由编排端统一执行。

## 7. MCP Server 启动约定

- 编排端入口：项目根目录执行 `python orchestrator_run_server.py`，以 stdio 模式启动。
- 默认数据库：`%USERPROFILE%\.orchestration\state.db`；设置 `ORCHESTRATION_DB` 可覆盖。
- 服务启动后向 stderr 输出 banner：`orchestration-mcp server started, protocol_version=1.1.0, schema_version=1`；stdout 仅用于 JSON-RPC。
- stdio 消息格式：每行一个 JSON-RPC 2.0 对象。
- 注册编排工具：`dispatch_group`、`poll_status`、`answer_decision`、`cancel_group`、`coordinate_next`、`submit_verification`、`reconcile_run`、`get_artifacts`。
- `ProtocolError` 以 MCP `tools/call` 结果返回，`isError=true`，正文包含 `{ "error": { "code": "...", "message": "..." } }`；不返回异常栈。
