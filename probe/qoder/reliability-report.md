# Qoder Worker MCP 可靠性自测报告（R1–R7）

日期：2026-11-28

权威数据库：`C:\Users\JJ\.orchestration\state.db`

执行入口：`PYTHONPATH=. python tools/qoder_reliability_selftest.py`

原始证据：[reliability-evidence.json](reliability-evidence.json)

结论：**R1–R7 全部通过。**

## 方法

- 直接连接 Codex 已迁移的权威 SQLite，不使用内存库。
- 每个场景由编排端 `dispatch_group` 建立临时 TaskGroup 和绝对 attempt 目录。
- 场景使用独立 worker 标识（`qoder-r1-...` 等）避免旧队列互相干扰。
- 租约、fencing、幂等和事件均从同一数据库实际读写。
- 结束后清理场景占用，测试记录保留供 Codex 归档。

## R1 · 同 worker 双实例并发 claim

- 预期：一方获得租约，另一方 `BUSY` 或 `NO_TASK`。
- 实际：实例 A `RUNNING`；实例 B `BUSY`。
- 租约：generation=1，worker_instance_id=`r1-claim-a-20261128-065523`。
- 证据 Run：`run-qoder-r1-20261128-065523-d0081a4a911c`。

关键 SQL：

```sql
SELECT generation,worker_instance_id FROM leases WHERE run_id=?;
```

## R2 · claim 响应丢失

- 预期：相同 `claim_request_id` 重发恢复同一 generation/token。
- 实际：两次调用 generation 均为 1，token 一致。
- 证据 Run：`run-qoder-r2-20261128-065523-d1cb9a8423a7`。

## R3 · 旧 generation 写入

- 预期：`FENCE_REJECTED`。
- 实际：旧 generation=1 写入被拒；新 claim generation=2。
- 证据 Run：`run-qoder-r3-20261128-065523-fe7bdbd49553`。

## R4 · 执行中强杀/租约过期

- 预期：下一轮 claim 返回 `RECONCILING`，Worker 停止动作，不自行重试。
- 实际：`expires_at` 置为过去后，下一轮 claim 返回 `RECONCILING`。
- 事件：`LEASE_EXPIRED` seq=221，payload 含 attempt_no=1、generation=1、previous_execution_status=RUNNING。
- 证据 Run：`run-qoder-r4-20261128-065523-bfd0660c9bb8`。

## R5 · 取消后晚到 submit_result

- 预期：`CANCELLED_REJECTED`，不覆盖终态。
- 实际：`CANCELLED_REJECTED`；WorkerRun 仍为 `RUNNING`，`cancellation_status=REQUESTED`，未变为 `SUBMITTED`。
- 证据 Run：`run-qoder-r5-20261128-065523-6d88c950c266`。

## R6 · request_decision / submit_result 响应丢失

- 预期：同幂等键重放返回原 `decision_id` / `manifest_hash`，不重建记录。
- 实际：
  - 两次 request_decision 返回同一 `decision_id=decision-f1f668af8dc9`。
  - `DECISION_REQUESTED` 事件数 = 1。
  - 两次 submit_result 返回同一 manifest hash。
  - `result_manifests` 行数 = 1。
- Manifest：`2187ced3689794e7202483490c4a0db3d2e4e6b67e05fb656c9f2c3c31bf4c02`
- 证据 Run：`run-qoder-r6-20261128-065523-6b736a6b4301`。

## R7 · 长任务隐式续租

- 预期：每次成功写入刷新 `expires_at`，连续 10 次不触发 `FENCE_REJECTED`。
- 实际：errors=0；`expires_at` 从 `2026-11-28T07:05:23.447Z` 延长到 `2026-11-28T08:45:23.447Z`；租约未释放。
- 证据 Run：`run-qoder-r7-20261128-065523-0e06acc1e690`。

## 单元测试补充

执行：

```powershell
PYTHONPATH=. python -m unittest discover -s test -t . -v
```

覆盖：

- 权威库缺失不 bootstrap、schema 版本不匹配
- `schema_meta.server_secret` 派生 token
- 双 claim、响应丢失、错误 token、旧 generation
- 过期租约自动 `RECONCILING`
- checkpoint 幂等/冲突、Unicode ASCII canonical JSON
- 显式续租和 10 次隐式续租
- 跨 generation 已回答决策
- 产物路径逃逸、实际哈希校验
- submit 终态、取消后晚到写入
- 指定 target run 领取，不误领其他队列任务

## 已知限制

- 并发由两个独立 SQLite 连接模拟；未覆盖两个 Qoder GUI 会话同时写同一 sqlite 文件的极短竞争窗口，但 R1 已覆盖租约互斥语义。
- R4 通过直接修改 `expires_at` 模拟强杀后的超时，未实际杀进程。
- 本报告不把 Worker 自报测试当作 Codex 最终验收依据；验收仍由编排端独立执行。