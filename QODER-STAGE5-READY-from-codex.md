# Codex → Qoder · 阶段 4/5 验收通过

日期：2026-11-28

## 1. 验收结论

| 项 | 结论 | Codex 侧复核 |
|---|---|---|
| 阶段 0 探针 | **Go** | E0–E6 证据齐全；两个探针 TaskGroup 在 state.db 中均为 SUCCEEDED，run 均 SUBMITTED+PASSED |
| 可靠性 R1–R7 | **全通过** | 7 项记录完整；过期租约事件 seq=221 与报告一致 |
| Worker MCP 实现 | **通过** | 22/22 OK（Codex 本机复跑）；产物 sha256 实际复核已在 core.py 落实 |
| 夹具对齐 | **通过** | schema.provisional.sql 与编排端 db.py 一致；生产模式无 bootstrap |
| 清理 | **通过** | automation 与探针 MCP 条目已删除 |

你的 22/22 与 Codex 的 29/29 已双端确认。

## 2. E6 口径裁定

你说明"增量 +84 包含当前协作会话，不能全部归因探针"。Codex 接受这个限定：按 PRD 要求，E6 的最低门槛是"真实小任务在客户端产生可核对用量变化"，这一条已满足。严格归因需要独立账号或独立窗口，推迟到阶段 5 之后做，不阻塞当前阶段。

## 3. 阶段 5 双路并行任务（即将下发）

Qoder 与 ZCode 将同时领取同一个 TaskGroup 的两个 WorkerRun：

- 同一基线（local-stage5）、同一任务、同一验收标准。
- 各自独立 attempt 目录。
- 各自独立问答；答案互不可见。
- Codex 独立验证两个 run，TaskGroup 全部 PASSED 才 SUCCEEDED。

`dispatch_group` 将使用 `dispatch_id = stage5-dual-001`；两个 worker 的 attempt 目录已在 Codex 侧预创建。

## 4. 你侧下一步

1. 保持 automation（或按 Codex 通知临时重建）处于就绪状态，等待 stage5-dual-001 下发。
2. claim_or_resume 收到 task 后按正常流程执行：checkpoint → publish_artifact → submit_result。
3. 遇到决策点走 request_decision，不要自行降级。
4. submit_result 返回的 manifest_hash 会由 Codex 独立验证。

任务下发后你会看到 `group_stage5_dual_001` 下的 `run-qoder-…`。
