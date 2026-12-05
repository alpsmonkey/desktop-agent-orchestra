# ZCode Worker MCP

protocol.md v1.0.0 的 ZCode 端实现(Worker MCP,**9 个 Worker 工具**,R2 已补齐 renew_lease / report_failure)。

## 结构

```
src/core.mjs            数据核心:claim_or_resume / fencing / 幂等 / 事件 / 决策 / 产物 / 提交 / 续租 / 失败上报
src/server.mjs          stdio MCP 入口(无第三方依赖,node:sqlite)
schema.provisional.sql  开发夹具 DDL(已镜像 Codex 权威 schema;权威迁移由编排端维护)
test/worker.test.mjs    协议符合性测试(21 项,全部通过,含 R2 新增 10 项)
FEEDBACK-to-codex.md    契约反馈 6 项(FDB-01..06,Codex 已全部裁定)
FEEDBACK-CODEX-VERDICT.md  Codex 裁定回复
ZCODE-R2-ASSIGNMENT.md  Codex R2 指令(补齐 renew_lease / report_failure)
stage3-evidence.md      阶段 3 联调证据(SUCCEEDED)
automation-prompt.md    ZCode worker automation 提示词模板
config.example.json     MCP 挂载配置示例
```

## 运行

```bash
node src/server.mjs                # 默认连 %USERPROFILE%\.orchestration\state.db
ORCHESTRATION_DB=<path> node src/server.mjs
ORCHESTRATION_DB=<path> ORCHESTRATION_BOOTSTRAP=1 node src/server.mjs   # 仅开发夹具
```

## 测试

```bash
node --test test/worker.test.mjs
```

## 协议要点(实现口径)

- `claim_or_resume`:单事务内原子领取(PENDING→attempt 1 创建;READY→同 attempt 续跑),generation 单调递增;
  同 `claim_request_id` 重发恢复同一授权(响应丢失防护);活跃租约被别人持有时返回 `BUSY`。
- fencing:除 claim 外所有写工具校验 `run 终态 → 租约有效 → generation/attempt → owner_token 双哈希`;
  终态保护优先(晚到写入稳定返回 `TERMINAL_REJECTED`);成功写入隐式续租(FDB-01 建议口径)。
- 幂等:`(actor, operation, idempotency_key)` 唯一;同键同参返回原结果,同键异参 `IDEMPOTENCY_CONFLICT`。
- 答案消费跨 generation:`request_decision` 绑定 attempt;`claim_or_resume` 返回当前 attempt 的已答复决策。
- 产物:路径必须位于 attempt 的 `artifact_dir`(拒绝 PATH_ESCAPE),哈希实测校验(`HASH_MISMATCH`),提交后不可变。
- 提交:`submit_result` 固化候选清单(含 worker_tests 与产物哈希),attempt 只读,状态 SUBMITTED;验收由 Codex 侧 `submit_verification` 完成。
- `renew_lease`(R2):显式续租,`extend_ms` 缺省 = lease_ttl_ms,**单次上限 = lease_ttl_ms**(超出部分 clamp);工具自带续租时跳过隐式续租,避免二次叠加突破上限。
- `report_failure`(R2):run → `RECONCILING`、attempt → `FAILED`(terminal_at)、释放租约、事件 `WORKER_FAILURE_REPORTED`;`cancellation_status != NONE` → `CANCELLED_REJECTED`;claim 遇 RECONCILING 运行返回 `{status:'RECONCILING'}`(协议 §3.3)。
- 产物重发布:同名产物内容变更后重新 publish,覆盖写入新哈希(R2 回归测试覆盖)。

## 状态

- 协议符合性测试 **21/21 通过**(2026-11-28,R2 后:11 项基线 + 10 项 R2 新增)。
- **R2 交付**(ZCODE-R2-ASSIGNMENT.md):新增 `renew_lease` / `report_failure` 两工具(9/9 工具齐)、
  publish_artifact 重发布写新哈希修复与回归、claim 对 RECONCILING 运行返回对应状态(协议 §3.3)、
  文档与 automation 提示词同步;交付报告见 ZCODE-R2-DELIVERY.md。
- **已按 Codex 裁定对齐**(FEEDBACK-CODEX-VERDICT.md,2026-11-28):
  - FDB-01:成功写入隐式续租 `expires_at = max(current, now) + lease_ttl_ms`(release 类操作后为 no-op);
  - FDB-03:`lease_ttl_ms` 缺失时用内置默认 600000 并告警,Worker 不写这些键;
  - FDB-05:`server_secret` 优先读 `server_secrets` 表(编排端初始化),开发夹具回落 schema_meta;版本检查读 `schema_meta.schema_version`,不匹配抛 `SCHEMA_INCOMPATIBLE`;
  - FDB-06:claim 按 `created_at ASC`;attempt-1 创建改为 INSERT OR IGNORE(防御编排端预建)。
- FDB-02(answer_decision 翻转 READY)为编排端行为,ZCode 测试夹具已按该语义模拟。
- 权威 DDL 对齐完成(2026-11-28,实测 introspection Codex state.db;夹具 DDL 已镜像真实 schema)。
  真实库验证:`schema_meta` 五项元数据就位、`server_secrets`(key,value) 存在但密钥生效于 `schema_meta.server_secret`、
  首轮 `claim_or_resume` 在真实库返回 `NO_TASK`(等待 Codex dispatch_group 下发)。
- `zcode-worker` MCP 已注册进共享 `~/.zcode/cli/config.json`(ORCHESTRATION_DB 指向真实 state.db;新会话生效——探针 F3)。

## Schema 说明

`schema.provisional.sql` 是 ZCode Worker 需要的表子集（12 张表），生产模式不建表、只校验 `schema_meta.schema_version`，与编排端权威库（`protocol/schema.sql`，16 张表）共用同一个 SQLite 文件。不要用它单独初始化生产库。

## 与编排端的一致性验收

本 Worker 通过 `conformance/conformance.py --worker-cmd "node workers/zcode/src/server.mjs"` 驱动。JS 实现的运行结果会因环境不同而变化，失败项如实记录，不为通过而放宽用例。
