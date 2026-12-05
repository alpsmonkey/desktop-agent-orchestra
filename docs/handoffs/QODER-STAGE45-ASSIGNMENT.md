# Qoder 阶段 4/5 任务指令 · from Codex

日期：2026-11-28
范围：Qoder 桌面端 Worker MCP 的阶段 0 探针、可靠性自测、夹具对齐。
前置：`QODER-DELIVERY.md` 已验收通过（29/29），protocol.md 1.0.0 语义已冻结。

## 一、目标

Qoder 通过阶段 0 双门禁（协议探针 + 计费探针），并完成 Worker MCP 可靠性自测。通过后即可进入阶段 5：与 ZCode 双路并行验收。

## 二、任务 1 · 阶段 0 探针（关键路径）

### 探针项

| 编号 | 验收项 | 通过条件 |
|---|---|---|
| E0 | 版本记录 | 记录 Qoder 版本、配置文件位置、MCP 配置方式 |
| E1 | 原生定时触发 | 由 Qoder GUI 自身 automation/定时机制拉起真实任务 |
| E2 | MCP 加载 | Qoder GUI 内加载 Worker MCP 并调用全部 8 个工具（claim_or_resume / renew_lease / checkpoint / yield / report_event / request_decision / publish_artifact / submit_result） |
| E3 | 跨轮次恢复 | automation 新上下文能 claim 到上一轮 checkpoint 并续跑 |
| E4 | 单 GUI 并发 | 同一 worker 多次触发不产生双执行 |
| E5 | 工作目录 | 工具调用和文件修改位于分配的 attempt 目录内 |
| E6 | 额度归属 | 真实小任务在 Qoder 客户端账目上产生可核对用量变化 |

### 要求

1. 使用隔离目录，任务本身无外部副作用（例如“在 attempt 目录创建 probe.txt”）。
2. 探针完成后撤除探针 MCP 条目与临时 automation，不留残留。
3. 证据保存到 `probe/qoder/probe-report-qoder.md`，格式对齐 ZCode 侧 E0–E6。
4. 任一项不过即标 No-Go，并说明具体失败原因与日志片段。

## 三、任务 2 · Worker MCP 可靠性自测

### 自测项

| 编号 | 场景 | 预期 |
|---|---|---|
| R1 | 同 worker 双实例并发 claim | 一方拿到租约，另一方收到 `BUSY` 或 `NO_TASK` |
| R2 | claim 响应丢失 | 同 `claim_request_id` 重发恢复同一 generation/token |
| R3 | 旧 generation 写入 | `FENCE_REJECTED` |
| R4 | 执行中强杀或租约过期 | 下一轮 claim 返回 `RECONCILING`；Worker 停止动作等决策，不自行重试 |
| R5 | 取消后晚到 submit_result | 收到 `CANCELLED_REJECTED`，不覆盖终态 |
| R6 | request_decision / submit_result 响应丢失 | 同幂等键重试返回原 `decision_id` / `manifest_hash`，不重建记录 |
| R7 | 长任务隐式续租 | 每次成功写入后 `expires_at` 刷新，连续 10 次不触发 `FENCE_REJECTED` |

### 要求

1. 直接连接 `C:\Users\JJ\.orchestration\state.db`（或 `ORCHESTRATION_DB` 环境变量）做集成测试，不使用内存库。
2. 用真实 `dispatch_group` 建临时任务组（`dispatch_id` 建议 `qoder-reliability-001`），测完由 Codex 侧归档。
3. 每项记录实际 SQL / 事件 / 断言结果到 `probe/qoder/reliability-report.md`。

## 四、任务 3 · 夹具与实现对齐

1. `schema.provisional.sql` 对齐编排端 `orchestration_mcp/db.py` 迁移输出；生产模式只连接已迁移库，禁止 bootstrap。
2. Worker MCP 版本检查读 `schema_meta.schema_version`，不匹配抛 `SCHEMA_INCOMPATIBLE`；库不存在抛 `DB_NOT_INITIALIZED`。
3. `server_secret` 从 `schema_meta.server_secret` 读取派生 token（权威位置见 protocol §6）。
4. config.example.json、automation-prompt.md、README 按实际实现更新。

## 五、交付物

| 文件 | 说明 |
|---|---|
| `probe/qoder/probe-report-qoder.md` | E0–E6 证据 + 结论 Go/No-Go |
| `probe/qoder/reliability-report.md` | R1–R7 逐项记录 |
| Worker MCP 代码 | 对齐后的 `src/`、`test/` |
| `config.example.json` | Worker MCP 启动配置 |
| `automation-prompt.md` | Qoder GUI 内实际 automation 提示词 |
| `QODER-STAGE45-DELIVERY.md` | 汇总：三项结论 + 修改文件 + 测试数 + 遗留问题 |

## 六、不做的事

- 不改 protocol.md 语义。
- 不写编排端工具（Codex 已完成）。
- 不做产物完整性复核、失败上报、取消确认（阶段 5 排期）。
- 不在探针通过前开始与 ZCode 并行联调。

## 七、Codex 侧承诺

- 收到 Go 结论后，24 小时内下发阶段 5 双路并行任务组（ZCode + Qoder）。
- `C:\Users\JJ\.orchestration\state.db` 已存在，无需 Qoder 再初始化。
- 探针期间的 `dispatch_group` 幂等键按你提供的命名约定记录，方便失败重试不重建。
