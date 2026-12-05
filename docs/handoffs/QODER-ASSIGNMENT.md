# Qoder 下一轮任务指令 · from Codex

日期：2026-11-28
项目根：`C:\Users\JJ\Documents\Qoder\2026-11-28\3135cd77\orchestration-mcp`
当前测试基线：14/14 OK
当前 protocol.md 版本：1.0.0（Qoder 已同步 `renew_lease`、隐式续租、secret 权威位置、幂等判定、claim 排序）

## 一、优先级与范围

三项按顺序做，全部完成后交付给 Codex 联调。**不要跳到 Worker MCP 生产实现**；协议层先闭环。

### 任务 1 · reconcile_run 状态约束收紧

**目标**：禁止非法状态转换，防止旧 owner 或误操作重开终态。

**具体要求**

1. `reconcile_run` 前置检查 `worker_runs.execution_status`：
   - `SUBMITTED`：只允许 `cancel`；`resume_same_attempt` / `new_attempt_retry` / `mark_failed` 均拒绝。
   - `FAILED`：只允许 `new_attempt_retry`（Codex 明确决策后可重试）；其余拒绝。
   - `CANCELLED`：全部拒绝。
   - `RECONCILING`：四种 decision 全部允许（这正是失联恢复入口）。
   - `PENDING` / `READY` / `RUNNING` / `WAITING_CODEX`：全部允许。
2. 非法转换抛 `ProtocolError("INVALID_TRANSITION", detail)`。
3. 相同 `idempotency_key` + 相同 `decision` → 返回原结果（幂等）；同键不同 decision → `IDEMPOTENCY_CONFLICT`。
4. 更新 `tests/test_core.py`，新增至少 5 项：
   - SUBMITTED 拒绝 resume/new_attempt/mark_failed；
   - FAILED 仅允许 new_attempt_retry，其余拒绝；
   - CANCELLED 全拒绝；
   - RECONCILING 四种均允许（focus on `resume_same_attempt`）；
   - 同键异 decision 冲突。

### 任务 2 · 过期租约自动 RECONCILING

**目标**：编排端可自动发现失联 run，不再依赖 Codex 人工巡检。

**具体要求**

1. 新增 `OrchestrationEngine.reconcile_expired_leases()`：
   - 扫描 `leases` 表中 `released_at IS NULL AND expires_at < now_utc` 的记录。
   - 对应 `worker_runs.execution_status` 为 `RUNNING` 或 `READY`（RUNNING 中未释放、READY 中租约未释放但超时）→ 置为 `RECONCILING`。
   - `WAITING_CODEX` 也有租约，但等待答案是正常状态，**不转** RECONCILING；由 `question_ttl` 处理。
   - 写入事件 `LEASE_EXPIRED`，携带 run_id / attempt_no / generation。
   - 返回 `{"reconciled_runs": [...], "count": N}`。
2. `poll_status` 返回的 `reconciling` 列表从数据库实时读，不改签名。
3. `coordinate_next` 的 `reconciling` 查询已存在，保持不变。
4. 新增测试：
   - 正常租约不过期不转；
   - 到期 RUNNING 转 RECONCILING 且写事件；
   - 到期 READY 转 RECONCILING；
   - WAITING_CODEX 到期不转。
   - 用 monkeypatch 或直接 UPDATE leases.expires_at 到过去时间模拟，不真 sleep。

### 任务 3 · MCP Server 入口 + 工具注册

**目标**：把 `OrchestrationEngine` 暴露为 stdio MCP server，供 Codex 桌面端挂载。

**具体要求**

1. 新建 `orchestration_mcp/server.py`：
   - 使用 Python 3.14 stdlib 或 Qoder 已确认可用的轻量 MCP SDK（如 `modelcontextprotocol` Python SDK，若可用）。
   - 注册 8 个编排工具：`dispatch_group` / `poll_status` / `answer_decision` / `cancel_group` / `coordinate_next` / `submit_verification` / `reconcile_run` / `get_artifacts`。
   - `ProtocolError` → MCP 错误响应，带 `code` 与 `message`，不暴露栈。
   - 数据库路径：默认 `%USERPROFILE%\.orchestration\state.db`，支持 `ORCHESTRATION_DB` 覆盖。
   - `server_secret` 按 protocol §6 读 schema_meta；镜像同步逻辑复用 `db.ensure_server_secret()`。
2. 新建 `run_server.py`（项目根入口）：
   - `python run_server.py` 启动 stdio server。
   - 打印 banner：`orchestration-mcp server started, protocol_version=1.0.0, schema_version=1`。
3. 新增测试 `tests/test_server.py`：
   - 用内存 SQLite + direct engine 调用（不走真实 stdio）验证每个工具的注册函数映射正确；
   - `ProtocolError` 转换为 MCP error response 结构。
4. `README_CN.md` 增加“如何挂载到 Codex”一节，示例 JSON 配置。

## 二、验收标准

- `python -m unittest discover -s tests -v`：**至少 21/21 通过**（14 现有 + 至少 7 新增）。
- `python run_server.py` 可启动并打印 banner。
- protocol.md 不改语义，只可补充 server 启动约定一节。
- 三个任务每完成一项提交一次说明（可在同一份 markdown 中分节），含修改文件清单、测试数、关键实现点。

## 三、不做的事

- 不实现 Worker MCP 生产代码（8 个 Worker 工具是各 GUI 自己的事，不是 Qoder 本轮范围）。
- 不改 protocol.md 语义（除非发现实现需要明确一个新点，先反馈 Codex 裁决）。
- 不做产物完整性复核、失败上报、取消确认（阶段 5 项，下轮排）。
- 不引入 HTTP / WebSocket / 外部网络服务。

## 四、交付物

1. 代码修改：`orchestration_mcp/core.py`、`orchestration_mcp/server.py`、`orchestration_mcp/db.py`（如需）、`run_server.py`。
2. 测试：`tests/test_core.py` 追加 + 新建 `tests/test_server.py`。
3. `QODER-DELIVERY.md`：三项交付说明 + 测试证据 + 挂载示例。
4. protocol.md 补充 §7 “MCP Server 启动约定”（只加不改）。

完成后把 `QODER-DELIVERY.md` 放在项目根，Codex 会读并做代码复核 + 一起跑联调。
