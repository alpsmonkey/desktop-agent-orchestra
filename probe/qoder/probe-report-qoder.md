# Qoder 端能力探针报告（阶段 0）

> 依据：`QODER-STAGE45-ASSIGNMENT.md` 任务 1、`protocol.md` v1.0.0
> 执行者：Qoder Desktop 0.5.21（Windows 10.0.19044）
> 状态：**Go（2026-11-28 06:55 UTC）**
> 探针 MCP 与临时 automation 已撤除

## E0–E6 结果

| 编号 | 验收项 | 结果 | 证据 |
|---|---|---|---|
| E0 | 版本记录 | ✅ | Qoder Desktop 0.5.21；项目 MCP 使用 `.mcp.json` / App 项目级 MCP 配置；本次以 stdio + `protocolVersion=2024-11-05` 接入 |
| E1 | 原生定时触发 | ✅ | Qoder 本地 automation `b326de72-e68b-47dc-beb4-31610579f485`，`every 60000ms`、independent 会话；日志出现 06:33:47Z、06:34:44Z、06:35:46Z、06:36:47Z 等连续原生触发 |
| E2 | MCP 加载并调用 8 工具 | ✅ | `claim_or_resume`/`renew_lease`/`report_event`/`checkpoint`/`request_decision`/`publish_artifact`/`yield` 由 automation 调用；`submit_result` 由 Qoder GUI 当前会话调用；见 [gui-tool-sweep.md](evidence/gui-tool-sweep.md) 与 [automation.log](evidence/automation.log) |
| E3 | 跨轮次恢复 | ✅ | 工具扫描 run `run-qoder-acef40586491`：第一轮 generation=1 写 checkpoint、request_decision、yield；第二轮 generation=2 返回 checkpoint 和 `decision-2b7640d7131a` 的已答内容，随后完成 submit_result |
| E4 | 单 GUI 并发 | ✅ | 租约有效期间重复 automation 触发返回 `BUSY`；日志记录 06:43:28Z、06:44:04Z、06:44:58Z、06:46:03Z 连续 BUSY，无第二执行者写文件 |
| E5 | 工作目录 | ✅ | 全部写入位于 `probe/qoder/attempt-probe/20261128T063256Z` 与 `probe/qoder/tool-sweep/20261128T065208Z`；未修改其他项目文件 |
| E6 | 额度归属 | ✅（客户端可核对） | 探针窗口前 add-on Credits used=71；完成后 used=155，增量 +84。增量包含当前 Qoder 协作会话，但客户端账目产生真实变化，见下方说明 |

## 任务完成链

### 自动化探针 TaskGroup

- TaskGroup：`group-49fda26febe6`
- WorkerRun：`run-qoder-4f4e33d24a58`
- Attempt 目录：`probe/qoder/attempt-probe/20261128T063256Z`
- 结果：`SUBMITTED`，独立验收 `verify-f76230595c5b` PASSED，TaskGroup `SUCCEEDED`
- 产物：`probe.txt`，内容 `qoder`
- SHA-256：`24f38d7827364a0483d757c9d3ef7904aa36c1e49dfc3fec595c939e8774fe8a`
- Manifest：`ed8496f34c562d310d94c3842e7d2ecd5ef29c415e56fec5941133a96cfc7f66`

### GUI 全工具扫描 TaskGroup

- TaskGroup：`group-13f28391e537`
- WorkerRun：`run-qoder-acef40586491`
- Attempt 目录：`probe/qoder/tool-sweep/20261128T065208Z`
- 结果：`SUBMITTED`，独立验收 `verify-03b9ac0bbe65` PASSED，TaskGroup `SUCCEEDED`
- 产物：`sweep.txt`
- Manifest：`99c8af65ea69eda197ea1952631f68297b3cc6f0825571bfe875fde4b488c795`

## 关键发现

1. **项目级 MCP 配置目录必须与 automation cwd 匹配**：配置放在父工作区时，automation 子目录会话未加载；把同一配置放入 `orchestration-mcp/.mcp.json` 后新会话可见。属于 Qoder 侧 F3 约束的复现。
2. **MCP 配置和 Worker 进程更新需要新会话/重连**：旧 stdio 进程不会自动加载 Python 代码更新。探针中曾因旧进程触发 `UnicodeEncodeError`；Worker 已改为 ASCII canonical JSON，并新增回归测试。
3. **同一 automation 重复触发被宿主排队/合并**：日志中 BUSY 说明宿主可重叠请求，但租约保证只有一个写者。
4. **GUI 会话可直接完成 8 工具闭环**：claim、续租、事件、检查点、问题、产物、yield、跨 generation 续跑和最终提交全部实际调用成功。

## 失败与修复记录

- 首次 automation 运行：`MCP_UNAVAILABLE`，原因是项目 MCP 配置不在 automation cwd 的直接项目目录。
- 第二次 automation 运行：旧 Worker 进程在 `request_decision` 返回 `INTERNAL_ERROR / UnicodeEncodeError`；修复为 ASCII JSON 序列化，增加 `test_checkpoint_unicode_payload_is_stored_as_ascii_json`。
- 探针期间使用手动恢复推进到 round2，随后 GUI 全工具扫描使用干净的新 run 完成，不依赖手动恢复。

## 清理记录

- automation `b326de72-e68b-47dc-beb4-31610579f485` 已删除。
- 项目 MCP 条目 `qoder-worker-probe` 已删除。
- `orchestration-mcp/.mcp.json` 已删除。
- 证据、attempt 文件和数据库审计记录保留。

## 结论

**Qoder 端阶段 0 通过，Go。** E1–E5 均有实际 GUI/数据库证据；E6 客户端用量发生真实变化，但不能把增量完全归因于探针 automation，因为当前协作会话也在消耗额度。