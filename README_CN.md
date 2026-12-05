# 编排 MCP 使用说明

## 项目定位

Codex 桌面端只实现编排 MCP（本目录）。WorkBuddy、ZCode、Qoder 分别自行实现各自的 Worker MCP，连接同一个本机 SQLite 数据库，遵循 `protocol.md` 契约。

## 快速启动

```powershell
cd C:\Users\JJ\Documents\Qoder\2026-11-28\3135cd77\orchestration-mcp
$env:PYTHONPATH = '.'
python -m unittest discover -s tests -v
```

29 项测试覆盖：核心闭环、下发幂等、领取恢复、generation/token fencing、租约续期、待决策、非法决策回滚、取消竞争、reconcile 状态矩阵、过期租约自动恢复、独立验收，以及 MCP Server 工具注册、协议错误映射和 stdio 启动。

## 如何挂载到 Codex

在 Codex MCP 配置中加入：

```json
{
  "mcpServers": {
    "orchestration": {
      "command": "python",
      "args": ["run_server.py"],
      "cwd": "C:\\Users\\JJ\\Documents\\Qoder\\2026-11-28\\3135cd77\\orchestration-mcp",
      "env": {
        "PYTHONPATH": ".",
        "ORCHESTRATION_DB": "C:\\Users\\JJ\\.orchestration\\state.db"
      }
    }
  }
}
```

服务以 stdio JSON-RPC 工作；启动 banner 写入 stderr，工具响应写入 stdout。

## 数据库路径

默认：`%USERPROFILE%\.orchestration\state.db`。可用环境变量 `ORCHESTRATION_DB` 覆盖。

## 编排工具清单

| 工具 | 用途 |
|---|---|
| `dispatch_group` | 创建任务组和多个 WorkerRun，支持 `dispatch_id` 幂等 |
| `poll_status` | 按任务组读事件、运行状态、待决策项（支持 `after_seq` 游标和 `timeout_ms` 长轮询） |
| `answer_decision` | Codex 回答问题或审批，绑定幂等键 |
| `cancel_group` | 请求取消（只写 REQUESTED，不伪称已停止） |
| `coordinate_next` | 领取协调租约，返回待决策、待验证、失联、可重试列表 |
| `submit_verification` | 提交 Codex 独立验证证据和结论 |
| `reconcile_run` | 失联后决策：恢复同 attempt / 新 attempt 重试 / 标记失败 / 取消 |
| `get_artifacts` | 读取产物清单和哈希 |

## Worker MCP 对接

各 GUI 的 Worker MCP 按 `protocol.md` 第 3 节实现 8 个工具，连接同一个数据库文件，遵循租约校验和幂等键规则。Worker MCP 不建表、不迁移、只写自己允许的运行。

## 关键协议约束

1. 答案绑定 `decision_id + run_id + attempt_no`，不绑定 generation——新回合续跑可消费已答复决策。
2. 领取用 `claim_request_id` 幂等，响应丢失后重发恢复同一授权。
3. 所有写操作带 `generation + owner_token`，旧 generation 影响行数为零拒绝。
4. `submit_verification` 在同一事务中检查取消状态，防止取消竞争。
5. attempt 失败与 WorkerRun 终态 `FAILED` 分层；仅 Codex `reconcile_run(mark_failed)` 才进终态。

## 阶段 0 之前不做的

- 不启动 HTTP 服务，不操作 GUI 窗口。
- 不代写三个 GUI 的生产 Worker MCP。
- 不在能力探针通过前承诺三 GUI 全自动交付。
