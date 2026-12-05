# Qoder GUI 工具全量调用证据

日期：2026-11-28

会话：Qoder Desktop 0.5.21 当前 GUI 会话（项目 MCP `qoder-worker-probe`）

目标 TaskGroup：`group-13f28391e537`

目标 WorkerRun：`run-qoder-acef40586491`

## 调用顺序与结果

| # | 工具 | 关键输入 | 实际结果 |
|---|---|---|---|
| 1 | `claim_or_resume` | `claim_request_id=qoder-stage0-tools-claim-001` | generation=1，run=`run-qoder-acef40586491` |
| 2 | `renew_lease` | `extend_ms=120000` | `lease_expires_at=2026-11-28T07:04:11.814Z` |
| 3 | `report_event` | `probe_tool_sweep` + 文件 sha256 | `seq=163` |
| 4 | `checkpoint` | phase=`sweep-round1` | `{"status":"saved"}` |
| 5 | `request_decision` | QUESTION | `decision_id=decision-2b7640d7131a` |
| 6 | `publish_artifact` | name=sweep | `artifact_id=artifact-1207a8e6783b` |
| 7 | `yield` | idempotency key `...-yield` | released，`WAITING_CODEX` |
| 8 | `claim_or_resume` | claim-002，跨轮次 | generation=2，返回 checkpoint 和已回答决策 |
| 9 | `submit_result` | changed_files=`sweep.txt` | `manifest_hash=99c8af65ea69eda197ea1952631f68297b3cc6f0825571bfe875fde4b488c795` |

## 跨轮次证据

第二轮 claim 返回：

- `generation=2`
- `checkpoint.phase=sweep-round1`
- `pending_decisions[0].decision_id=decision-2b7640d7131a`
- `pending_decisions[0].status=ANSWERED`
- `pending_decisions[0].answer=Approved for stage 0 tool sweep.`

## 文件与验收

- 文件：`probe/qoder/tool-sweep/20261128T065208Z/sweep.txt`
- 内容：`qoder`
- SHA-256：`24f38d7827364a0483d757c9d3ef7904aa36c1e49dfc3fec595c939e8774fe8a`
- Codex 独立验收：`verify-03b9ac0bbe65`，PASSED
- TaskGroup 状态：`SUCCEEDED`

## 清理

- 探针 automation `b326de72-e68b-47dc-beb4-31610579f485` 已删除。
- 项目 MCP 条目 `qoder-worker-probe` 已删除。
- 临时 `orchestration-mcp/.mcp.json` 已删除。
- 证据与 attempt 文件保留。