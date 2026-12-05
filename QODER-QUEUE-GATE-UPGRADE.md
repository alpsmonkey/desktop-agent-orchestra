# Qoder Worker 低 Token 轮询升级说明

> 同步对象：Codex Desktop 协调者  
> 更新日期：2026-11-29  
> 范围：仅升级 Qoder Worker 的任务发现方式，不改变桌面 Agent 编排协议

## 1. 升级结论

Qoder Worker automation 已从“每轮先启动模型，再由模型调用 MCP 查询队列”升级为：

1. Qoder Desktop 触发 automation Prompt。
2. 项目级 `UserPromptSubmit` command Hook 先执行本地 Python 脚本。
3. 脚本以只读方式查询权威 SQLite 队列。
4. 没有可领取任务时，在模型调用前终止本轮。
5. 有可领取任务时放行，后续仍由原有 Worker MCP 完成 claim、租约、fencing、checkpoint 和提交。

本次升级没有改变 Codex 的协调接口，也没有改变 Worker MCP 的工具语义。Codex 仍按原协议下发任务、回答决策和做最终验收。

## 2. 对 Codex 的影响

### 2.1 无需改动

- `protocol_version=1.0.0`、`schema_version=1` 不变。
- Codex 侧 Orchestration MCP 的 8 个工具不变。
- Qoder 侧 Worker MCP 的 9 个工具不变。
- TaskGroup、WorkerRun、Attempt、Lease、Decision 数据模型不变。
- `dispatch_group`、`claim_or_resume`、决策回灌、产物发布、结果提交和最终验收流程不变。
- 不需要 Codex 提供 token、cookie、授权头或新增网络服务。

### 2.2 行为变化

- Qoder 空轮不再进入模型，只执行一次轻量 SQLite 查询。
- Qoder 有任务时才进入原有模型执行流程。
- 最终是否允许 Worker 写入，仍以 `claim_or_resume` 的返回为准；脚本预检不是领取操作。

## 3. 实现结构

### 3.1 队列预检脚本

文件：[qoder_queue_gate.py](C:/Users/JJ/Documents/Qoder/2026-11-28/3135cd77/orchestration-mcp/tools/qoder_queue_gate.py)

核心约束：

- 使用 SQLite `mode=ro` 打开权威数据库。
- 设置 `PRAGMA query_only=ON`。
- 不 claim、不更新状态、不释放租约、不 bootstrap。
- 只处理 Prompt 开头为 `[QODER-WORKER-AUTOMATION]` 的 `UserPromptSubmit` 事件。
- 普通用户 Prompt 和正文中间嵌入标记的 Prompt 不触发队列查询。
- 日志不记录 Prompt 正文、owner token、cookie 或授权头。

可领取条件与 Worker claim 语义保持一致，并额外拦截需要 reconcile 的过期未释放租约：

- `worker_id='qoder'`。
- `execution_status IN ('PENDING','READY','WAITING_CODEX')`。
- `cancellation_status='NONE'`。
- 当前 attempt 没有 active lease。
- `RUNNING` 或 `READY` 不存在 expired unreleased lease。
- 当前 attempt 没有 `PENDING` decision。

输出行为：

- 有任务：stdout 输出 `{}`，exit 0，记录 `ALLOW`。
- 无任务：输出 `continue:false`、`stopReason:NO_TASK`、`suppressOutput:true`，exit 0，记录 `NO_TASK`。
- 数据库缺失、schema 不兼容或查询异常：记录 `ERROR` 后 fail-open，避免数据库故障把任务永久饿死。

### 3.2 生产项目 Hook

文件：[settings.local.json](C:/Users/JJ/Documents/Qoder/2026-11-28/3135cd77/orchestration-mcp/.qoder/settings.local.json)

关键配置：

- Hook 类型：`UserPromptSubmit / command`。
- Python：`D:\Python\python.exe`。
- 权威数据库：`C:\Users\JJ\.orchestration\state.db`。
- 生产预检日志：[production-queue-gate.jsonl](C:/Users/JJ/Documents/Qoder/2026-11-28/3135cd77/orchestration-mcp/probe/qoder/evidence/production-queue-gate.jsonl)。
- 超时：10 秒。

### 3.3 生产 automation

- 名称：`Qoder Worker 常驻执行器`
- ID：`78a45c8f-57d4-4114-bc1d-c3295ce8eee6`
- 当前 revision：`4`
- 调度：每 120 秒
- 输出模式：`merged`
- 模型：`hmodel`
- 权限模式：`bypassPermissions`
- 状态：`enabled`

本次只在实际 Prompt 最前面添加：

```text
[QODER-WORKER-AUTOMATION]
```

原 15 步 Worker 执行语义完整保留，包括 claim、日志、checkpoint、yield、report_failure、request_decision、publish_artifact、submit_result 和 fencing 处理。

## 4. 验证证据

### 4.1 自动化测试

- 队列预检测试：14 项通过。
- Worker core、Worker server 与队列预检合计：41 项通过。
- Orchestration core、Orchestration server：42 项通过。
- `py_compile` 通过。
- 生产 Hook JSON 解析通过。

队列测试覆盖了空队列、active lease、pending decision、answered decision、cancelled、reconciling、released lease、expired unreleased lease、非 Qoder run、缺失数据库、schema 不兼容、普通 Prompt、嵌入标记和敏感日志内容。

### 4.2 Runtime 探针

独立探针已停用。

无任务探针证据：

- Hook 成功执行。
- transcript 只有 Prompt 接收、Hook 和 materialize 事件。
- 没有 `input.prompt.submitted`、`turn.started`、`loop.iteration.started` 或 Assistant 内容。
- 证明空队列在模型调用前终止。

有任务探针证据：

- 探针数据库写入 `PENDING` run 后记录 `ALLOW`。
- transcript 出现模型 turn 和 Assistant 回复 `PROBE_MODEL_TURN_ENTERED`。
- automation 正常完成。

### 4.3 生产空队列验证

生产手动运行和随后定时运行均记录 `NO_TASK`：

```json
{"timestamp":"2026-11-29T01:24:06.924Z","decision":"NO_TASK","duration_ms":118.5}
{"timestamp":"2026-11-29T01:24:47.621Z","decision":"NO_TASK","duration_ms":115.0}
```

对应 production session transcript 在 09:24 的两个运行窗口中只有 Hook 事件，没有模型 turn。production automation 在两次空轮后仍为 `enabled`。

## 5. 已知限制

1. **空轮会被 Qoder 显示为 failed。**  
   Hook 本身 exit 0，但 Desktop 当前会把 `continue:false` 的 automation 运行记为 `failed`，错误码 `48716`。这不代表模型已经调用，也不代表任务领取失败。

2. **长期失败阈值尚未验证。**  
   已观察到探针连续 3 次、生产连续 2 次空轮失败后仍保持 enabled，但没有验证 Qoder 更长时间的自动停用阈值。

3. **预检与 claim 存在竞态。**  
   脚本放行后，任务可能被其他执行器领取。最终必须由 Worker MCP 返回 `NO_TASK`、`BUSY` 或 `RECONCILING`，Worker 不得绕过。

4. **首个真实生产任务的全链路尚未验证。**  
   当前生产队列为空。为遵守“不得向生产库写假任务”的约束，没有伪造生产任务。需要等 Codex 下发真实 Qoder 任务后，再验证生产 `ALLOW → claim_or_resume → 正常 Worker 执行`。

## 6. Codex 后续动作

正常下发任务无需调整。首个真实 Qoder 任务到达时，建议核对：

- 生产预检日志是否出现 `ALLOW` 和对应 `run_id`。
- Qoder automation 是否进入模型 turn。
- Worker 是否通过 `claim_or_resume` 成功领取。
- Worker 证据日志是否记录 generation、attempt、checkpoint 和最终状态。
- Codex 是否仍通过 `submit_verification` 独立验收，不采信 Worker 自报完成。

不得为了让预检通过而直接修改 `worker_runs`、租约或决策状态。

## 7. 回滚方式

如需回滚：

1. 删除生产项目级 [settings.local.json](C:/Users/JJ/Documents/Qoder/2026-11-28/3135cd77/orchestration-mcp/.qoder/settings.local.json)。
2. 移除生产 automation Prompt 首行的 `[QODER-WORKER-AUTOMATION]`。
3. 保留其余 Prompt、120 秒调度和 Worker MCP 配置不变。

回滚后恢复为“模型先启动，再调用 MCP 查询队列”的旧行为。
