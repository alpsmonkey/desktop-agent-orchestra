# Qoder Worker MCP

Qoder Desktop 侧的 Worker MCP，实现 `protocol.md` v1.0.0 的 Worker 工具，并补充编排端 R2 契约的 `report_failure`，直连 Codex 编排端已迁移的本机 SQLite 权威库。

## 目录

```text
workers/qoder/qoder_worker_mcp/core.py      Worker 事务、租约、fencing、幂等和结果提交
workers/qoder/qoder_worker_mcp/server.py    stdio MCP 注册与错误映射
run_worker_server.py        启动入口
protocol/schema.sql      开发夹具 DDL（生产禁止 bootstrap）
test/                       Worker 单元/协议测试
tools/qoder_reliability_selftest.py  R1-R7 权威库集成自测
probe/qoder/               阶段 0 与可靠性证据
config.example.json        Qoder MCP 配置示例
automation-prompt.md       专用 automation 提示词
```

## 启动

```powershell
cd <仓库根目录>  # desktop-agent-orchestra
$env:ORCHESTRATION_DB = "$env:USERPROFILE\.orchestration\state.db"
python run_worker_server.py
```

stdout 只输出 JSON-RPC；banner 输出到 stderr。生产模式不会创建表，也不会生成数据库：

- 数据库不存在 → `DB_NOT_INITIALIZED`
- `schema_meta.schema_version` 不匹配 → `SCHEMA_INCOMPATIBLE`
- `protocol_version=1.1.0` / `schema_version=1` 起新增 `UNVERIFIABLE` 中间态、
  settlement 双重确认和错误响应 `recovery` 字段
- `server_secret` 只从 `schema_meta.server_secret` 读取
- owner token 按 `sha256(run_id:attempt_no:claim_request_id:server_secret)` 派生

仅测试可通过 `ORCHESTRATION_BOOTSTRAP=1` 使用 `protocol/schema.sql`；不要把该变量用于生产。

## 9 个工具

| 工具 | 说明 |
|---|---|
| `claim_or_resume` | 原子领取或恢复；支持同 `claim_request_id` 重放，返回 checkpoint / 已回答决策 |
| `renew_lease` | 显式续租，单次不超过 `lease_ttl_ms` |
| `checkpoint` | 保存跨轮次检查点 |
| `yield` | 在安全点释放租约；有待决策时进入 `WAITING_CODEX` |
| `report_event` | 上报进度和证据 |
| `request_decision` | 非阻塞提问/审批，返回 `decision_id` |
| `publish_artifact` | 校验 path 位于 artifact_dir 内；每次调用重新读取文件字节计算 sha256，再与声明值比对 |
| `submit_result` | 重新复核 artifact 实际哈希，冻结 manifest，进入 `SUBMITTED`，释放租约 |
| `report_failure` | 确定无法继续时上报故障；run → `RECONCILING`、attempt → `FAILED`、释放租约，写 `WORKER_FAILURE_REPORTED` |

所有写操作都要求 `run_id, attempt_no, generation, owner_token, idempotency_key`。成功写入会隐式续租。过期租约在下一次 claim 时转入 `RECONCILING` 并写 `LEASE_EXPIRED` 事件，Worker 不会自行重试。

## 失败处理路由

- **可重试错误**（网络抖动、短暂工具失败）：checkpoint 记录错误和下次步骤，然后 yield；下一轮继续。
- **确定无法继续**（输入缺失、依赖失败、验收标准无法满足）：调用 `report_failure(reason,error_code,details)` 后结束；不静默 yield、不无限重试、不自行降级。
- **正常完成且自测通过**：`publish_artifact` → `submit_result`。`submit_result` 只表示 `SUBMITTED`，最终验收仍归 Codex。

## 测试

```powershell
$env:PYTHONPATH = '.'
python -m unittest discover -s test -t . -v
python -m py_compile workers/qoder/qoder_worker_mcp/core.py workers/qoder/qoder_worker_mcp/server.py run_worker_server.py
python tools/qoder_reliability_selftest.py
```

可靠性自测直接连接 `%USERPROFILE%\.orchestration\state.db`，每次生成独立临时 TaskGroup 和 attempt 目录。

## 阶段 0 探针结论

- E1：Qoder 本地 automation 可按分钟触发并执行独立会话。
- E2：阶段 0 时 8 个 Worker 工具在 Qoder GUI 会话中完成真实调用；R2 新增 `report_failure` 后共 9 个。
- E3：第二轮 claim 获得新 generation，并消费上一轮 checkpoint 和已回答决策。
- E4：租约有效期间重复触发返回 `BUSY`，未发生双执行。
- E5：全部写入限定在分配的 attempt 目录。
- E6：Qoder 客户端用量可核对；探针窗口内 Credits 使用量发生变化。

证据见 `probe/qoder/probe-report-qoder.md` 与 `probe/qoder/reliability-report.md`。

## 已知边界

- MCP 配置变更对旧会话不生效，需要新会话。
- Qoder 宿主可能排队或合并同一 automation 的重复触发；Worker 租约仍是最终防线。
- Worker 只保护 MCP 写入；GUI 其他窗口或外部进程直接改文件不在 fencing 范围内。
- 产物完整性、失败上报、取消确认等阶段 5 项不在本目录本轮范围。
