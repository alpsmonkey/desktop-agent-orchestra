# Worker 通知 · protocol v1.1.0 生效

> 生效时间: 2026-11-28 · schema_version: 1（不变）· 编排端已重启
> 影响对象: ZCode Worker / Qoder Worker（均已部署 automation）
> 结论: **现有 Worker 无需改动，可继续运行**

## 变更摘要

### 1. Liveness 三态（新增 UNVERIFIABLE）

租约过期后 attempt 不再直接进入 RECONCILING，而是进入 UNVERIFIABLE 中间态。

- poll_status / coordinate_next 新增 unverifiable 列表。
- 宽限期（schema_meta.unverifiable_grace_ms = 300000ms）内 Worker 可通过 claim_or_resume 自动恢复（generation 递增，回到 RUNNING）。
- Worker 侧无需适配：现有轮询逻辑天然覆盖（UNVERIFIABLE 已加入 claimable 状态集）。

### 2. Settlement 双重确认（新错误码）

publish_artifact / submit_result 在事务内增加回读校验，落库后验证哈希一致性。

- 校验失败返回新错误码 SETTLEMENT_VERIFY_FAILED。
- Worker 收到此错误时应将操作视为 outcome unknown，可用相同幂等键重发。
- Worker 侧无需适配：现有重发逻辑已覆盖。

### 3. Mutation recovery 命令化（错误响应扩展）

ProtocolError 响应体新增可选 recovery 字段：{ "command": "...", "context": {...} }。

| 错误码 | recovery.command |
|---|---|
| FENCE_REJECTED | claim_or_resume |
| SETTLEMENT_VERIFY_FAILED | resubmit_with_same_idempotency_key |
| TERMINAL_REJECTED | null（不可恢复） |
| 其他错误码 | 不携带 recovery |

- Worker 可忽略 recovery 字段并沿用现有逻辑；读取后可更快定位恢复动作。

## 明确不变的部分

- 9 个 Worker 工具签名不变
- fencing 机制不变（generation + owner_token 双因素）
- claim_request_id 幂等语义不变
- server_secret 权威位置不变（schema_meta.server_secret）
- schema_version 仍为 1

## Worker 验证方式（可选）

重启 Worker MCP 后正常执行 claim_or_resume 即可确认兼容性。如需主动验证 recovery 字段，可对已释放租约执行一次 checkpoint，观察错误响应中是否携带 recovery.command = claim_or_resume。

## 不采纳（暂缓）

Orca 第 4 项 Blocking decision gate（kind = BLOCKING + 自动 yield）暂缓，未在本轮实现。
