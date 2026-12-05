# Qoder Worker 项目完整复用指南

> 适用场景：把当前 Qoder Worker 整套实现复制到另一台 Windows 电脑，重新连接 Codex Desktop 并投入运行。  
> 整理日期：2026-11-29  
> 项目根目录示例：`D:\Code\orchestration-mcp`

## 1. 项目是什么

本项目实现“Codex Desktop 唯一协调，Qoder Desktop 执行 Worker 任务”的本地编排闭环：

```text
Codex Desktop
  └─ orchestration MCP（stdio）
       └─ SQLite 权威库 state.db（WAL）
            └─ qoder-worker MCP（stdio）
                 └─ Qoder Desktop automation
                      └─ 在分配的 worktree/artifact_dir 中执行
```

关键点：

- Codex 只负责下发、回答决策、恢复失联任务和最终验收。
- Qoder 只负责执行分配给 `worker_id=qoder` 的任务。
- 两个 MCP 都是本地 stdio 服务，不启动 HTTP/WebSocket。
- SQLite 是本地权威队列，Codex 和 Qoder 必须访问同一个数据库文件。
- Qoder Worker 不创建数据库、不执行生产迁移；数据库由 Codex 侧初始化。
- 模型任务必须由 Qoder Desktop 执行，不能用 CLI、UIA 或后台进程静默替代。

## 2. 当前版本与重要兼容性说明

### 2.1 当前实测版本

| 项目 | 当前值 |
|---|---|
| 权威库 `schema_version` | `1` |
| 权威库 `protocol_version` | `1.1.0` |
| Orchestration MCP 代码常量 | `protocol_version=1.1.0` |
| Qoder Worker 代码常量 | `protocol_version=1.0.0` |
| MCP 传输协议 | `2024-11-05` |
| Python 实测版本 | `3.14.5` |
| Qoder Desktop 实测版本 | `0.5.21` |

### 2.2 必须注意的版本不一致

当前快照的文档和代码存在历史版本混合：

- `protocol.md` 仍写 `protocol_version=1.0.0`。
- `protocol-v1.1.0-draft.md` 写的是“草案、schema 2、未生效”。
- `WORKER-V1.1.0-NOTICE.md` 写的是“v1.1.0 已生效、schema 1”。
- Orchestration 代码和权威库实际是 `protocol_version=1.1.0 / schema_version=1`。
- Qoder Worker 代码 banner 仍是 `protocol_version=1.0.0 / schema_version=1`。

当前基础流程已通过测试和生产探针，但复用时应把代码当成一个完整快照整体复制，不要从其他机器单独替换某一个 MCP 目录。

另外，Qoder Worker 当前的过期租约处理仍会把任务置为 `RECONCILING`，并未实现 Orchestration v1.1.0 的 `UNVERIFIABLE` 宽限期自动恢复；队列预检脚本也不会为 `UNVERIFIABLE` 任务唤醒 Qoder。若新环境要求完整 v1.1.0 liveness 行为，需要先对齐 Worker core 和队列预检，不要直接假设已支持。

## 3. 组件与文件

### 3.1 Codex 侧

| 文件 | 作用 |
|---|---|
| `orchestration_mcp/db.py` | SQLite 连接、schema migration、默认参数、server secret |
| `orchestration_mcp/core.py` | 8 个编排工具的事务实现 |
| `orchestration_mcp/server.py` | stdio MCP 工具注册和错误映射 |
| `run_server.py` | Codex MCP 启动入口 |
| `orchestration_watcher.py` | 可选状态轮询脚本；当前硬编码了本机路径 |

Codex 侧 8 个工具：

1. `dispatch_group`
2. `poll_status`
3. `answer_decision`
4. `cancel_group`
5. `coordinate_next`
6. `submit_verification`
7. `reconcile_run`
8. `get_artifacts`

### 3.2 Qoder Worker 侧

| 文件 | 作用 |
|---|---|
| `src/worker_mcp/core.py` | Worker 事务、租约、fencing、幂等、产物和结果提交 |
| `src/worker_mcp/server.py` | 9 个 Worker 工具的 stdio MCP 注册 |
| `run_worker_server.py` | Qoder MCP 启动入口 |
| `tools/qoder_queue_gate.py` | 模型调用前的只读队列预检 |
| `.qoder/settings.local.json` | 项目级 `UserPromptSubmit` Hook |
| `.mcp.json` | Qoder Worker MCP 配置 |
| `automation-prompt.md` | 旧版提示词模板；当前生产提示词以本文附录为准 |

Qoder Worker 9 个工具：

1. `claim_or_resume`
2. `renew_lease`
3. `checkpoint`
4. `yield`
5. `report_event`
6. `request_decision`
7. `publish_artifact`
8. `submit_result`
9. `report_failure`

### 3.3 测试与证据

| 路径 | 用途 |
|---|---|
| `test/test_qoder_queue_gate.py` | 队列预检 14 项测试 |
| `test/test_worker_core.py` | Worker core 测试 |
| `test/test_worker_server.py` | Worker MCP 协议测试 |
| `tests/test_core.py` | Orchestration core 测试 |
| `tests/test_server.py` | Orchestration MCP 协议测试 |
| `tools/qoder_reliability_selftest.py` | R1–R7 可靠性自测，会写数据库 |
| `probe/qoder/` | 阶段 0、可靠性、队列预检和生产运行证据 |
| `QODER-QUEUE-GATE-UPGRADE.md` | 低 Token 队列预检升级说明 |

## 4. 复制到新电脑时带什么

### 4.1 建议复制

```text
orchestration-mcp/
├─ orchestration_mcp/
├─ src/worker_mcp/
├─ tools/
│  └─ qoder_queue_gate.py
├─ test/
├─ tests/
├─ run_server.py
├─ run_worker_server.py
├─ schema.provisional.sql
├─ protocol.md
├─ protocol-v1.1.0-draft.md
├─ WORKER-V1.1.0-NOTICE.md
├─ .mcp.json
├─ .qoder/settings.local.json
├─ automation-prompt.md
├─ QODER-QUEUE-GATE-UPGRADE.md
└─ QODER-WORKER-COMPLETE-GUIDE.md
```

### 4.2 不要直接复制

- `state.db`、`state.db-wal`、`state.db-shm`。
- `__pycache__/`、`*.pyc`。
- 生产日志、session transcript、自动化运行记录。
- 任何包含 `server_secret`、owner token、cookie 或授权头的文件。
- 旧电脑的绝对路径配置而不做修改。

新电脑应创建新的权威数据库和新的 `server_secret`。如果需要迁移旧任务，不属于普通复用范围，应单独设计数据库迁移和路径重写。

## 5. 新电脑部署步骤

### 步骤 1：安装 Python

需要 Python 3.10 或更高版本，当前实测为 3.14.5。项目只使用 Python 标准库，不需要 `pip install`。

确认：

```powershell
python --version
```

建议记录 Python 完整路径，例如 `D:\Python\python.exe`，后续 MCP 和 Hook 配置使用完整路径，避免依赖 PATH。

### 步骤 2：放置项目

示例：

```text
D:\Code\orchestration-mcp
```

打开 PowerShell：

```powershell
cd D:\Code\orchestration-mcp
$env:PYTHONPATH = '.'
```

### 步骤 3：运行测试

必须先 `cd` 到项目根目录再执行。不要从父目录运行 `python -m unittest discover -s test`，否则 Python 可能误发现标准库自带的 `test` 包并运行整套标准库测试。

```powershell
python -m unittest discover -s test -v
python -m unittest discover -s tests -v
python -m py_compile tools\qoder_queue_gate.py src\worker_mcp\core.py src\worker_mcp\server.py run_worker_server.py
python -m json.tool .mcp.json
python -m json.tool .qoder\settings.local.json
```

当前基线：

- 队列预检：14 项通过。
- Worker core/server + 队列预检：41 项通过。
- Orchestration core/server：42 项通过。

### 步骤 4：由 Codex 侧初始化权威数据库

只在协调端执行一次：

```powershell
$env:ORCHESTRATION_DB = "$env:USERPROFILE\.orchestration\state.db"
$env:PYTHONPATH = 'D:\Code\orchestration-mcp'
python -c "from orchestration_mcp.core import OrchestrationEngine; e=OrchestrationEngine(); print(e.db_path); e.close()"
```

成功后会创建：

```text
%USERPROFILE%\.orchestration\state.db
%USERPROFILE%\.orchestration\state.db-wal
%USERPROFILE%\.orchestration\state.db-shm
```

并写入：

- `schema_version=1`
- `protocol_version=1.1.0`
- `lease_ttl_ms=600000`
- `attempt_budget_ms=3600000`
- `poll_interval_ms=30000`
- `unverifiable_grace_ms=300000`
- 随机 `server_secret`

不要手动删除或改写 `server_secret`。Qoder Worker 禁止 bootstrap，生产环境不要设置 `ORCHESTRATION_BOOTSTRAP=1`。

### 步骤 5：配置 Codex MCP

在 Codex Desktop 的 MCP 配置中加入：

```json
{
  "mcpServers": {
    "orchestration": {
      "type": "stdio",
      "command": "D:\\Python\\python.exe",
      "args": [
        "D:\\Code\\orchestration-mcp\\run_server.py"
      ],
      "env": {
        "PYTHONPATH": "D:\\Code\\orchestration-mcp",
        "ORCHESTRATION_DB": "C:\\Users\\YourName\\.orchestration\\state.db"
      }
    }
  }
}
```

把 `YourName` 和 Python 路径替换为新电脑实际值。MCP 配置修改后需要新开会话或按宿主要求重载。

### 步骤 6：配置 Qoder Worker MCP

修改项目根目录 `.mcp.json`：

```json
{
  "mcpServers": {
    "qoder-worker": {
      "type": "stdio",
      "protocolVersion": "2024-11-05",
      "command": "D:\\Python\\python.exe",
      "args": [
        "D:\\Code\\orchestration-mcp\\run_worker_server.py"
      ],
      "env": {
        "ORCHESTRATION_DB": "C:\\Users\\YourName\\.orchestration\\state.db",
        "PYTHONPATH": "D:\\Code\\orchestration-mcp"
      }
    }
  }
}
```

在 Qoder Desktop 新开一个专用会话，确认 MCP 工具列表包含 9 个 Worker 工具。旧会话不会可靠加载新 MCP 配置。

### 步骤 7：配置低 Token 队列 Hook

修改 `.qoder/settings.local.json`：

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "D:\\Python\\python.exe",
            "args": [
              "D:\\Code\\orchestration-mcp\\tools\\qoder_queue_gate.py"
            ],
            "env": {
              "ORCHESTRATION_DB": "C:\\Users\\YourName\\.orchestration\\state.db",
              "QODER_QUEUE_GATE_LOG": "D:\\Code\\orchestration-mcp\\probe\\qoder\\evidence\\production-queue-gate.jsonl"
            },
            "timeout": 10,
            "statusMessage": "检查 Qoder 队列（脚本预检）"
          }
        ]
      }
    ]
  }
}
```

创建证据目录：

```powershell
New-Item -ItemType Directory -Force D:\Code\orchestration-mcp\probe\qoder\evidence
```

Hook 只处理 Prompt 开头为 `[QODER-WORKER-AUTOMATION]` 的 `UserPromptSubmit`。普通用户对话不会触发队列查询。

### 步骤 8：创建 Qoder automation

在 Qoder Desktop 创建本地 automation：

| 配置 | 值 |
|---|---|
| 执行目录 | `D:\Code\orchestration-mcp` |
| 调度 | 每 120 秒 |
| 输出模式 | `merged` |
| 模型 | 当前账号可用模型 |
| 权限 | 需要写 worktree 时使用 Full Access / bypassPermissions |
| Prompt | 使用本文附录，保留首行标记和 15 步语义 |

当前生产 automation 仅用于识别和记录：

- ID：`78a45c8f-57d4-4114-bc1d-c3295ce8eee6`
- 名称：`Qoder Worker 常驻执行器`
- revision：`4`

新电脑应创建新的 automation，不需要沿用旧 ID。

### 步骤 9：验证空队列行为

1. 确认权威库没有可领取的 Qoder run。
2. 手动运行一次 automation。
3. 检查 `production-queue-gate.jsonl` 是否出现 `decision=NO_TASK`。
4. 检查 Qoder session transcript，确认没有 `turn.started`、`loop.iteration.started` 或 Assistant 内容。
5. 确认 automation 仍为 `enabled`。

注意：Qoder 当前会把这种空队列阻断显示为 automation `failed`，错误码通常为 `48716`。这是宿主行为，不代表模型已经调用。

### 步骤 10：验证真实任务

由 Codex 通过 `dispatch_group` 下发一个真实、范围受控的 Qoder 任务，然后核对：

1. Hook 日志出现 `ALLOW` 和 `run_id`。
2. automation 进入模型 turn。
3. Worker 调用 `claim_or_resume` 成功。
4. Worker 只在分配的 `worktree_dir` 和 `artifact_dir` 内写入。
5. Worker 按协议 checkpoint/yield、请求决策或提交结果。
6. Codex 使用 `submit_verification` 做独立验收。

不要在 production 数据库手工插入假任务来“验证通过”。

## 6. 运行流程

### 6.1 正常任务

```text
Codex dispatch_group
  → worker_runs=PENDING
  → Qoder Hook 预检 ALLOW
  → Qoder claim_or_resume
  → execution_status=RUNNING，签发 generation + owner_token
  → Worker 在 worktree 执行
  → checkpoint / yield
  → 下一轮 claim_or_resume 恢复
  → publish_artifact
  → submit_result
  → execution_status=SUBMITTED
  → Codex submit_verification
  → verification_status=PASSED 或 FAILED
```

### 6.2 需要 Codex 决策

```text
Worker request_decision
  → 写 decision_requests，status=PENDING
  → execution_status=WAITING_CODEX
  → Worker yield
  → Codex answer_decision
  → 下一轮 claim_or_resume 返回已回答决策
```

### 6.3 失联与恢复

- 租约过期后，当前 Qoder Worker 路径会进入 `RECONCILING`。
- Codex 通过 `coordinate_next` / `poll_status` 发现异常。
- Codex 使用 `reconcile_run` 选择：
  - `resume_same_attempt`
  - `new_attempt_retry`
  - `mark_failed`
  - `cancel`
- Worker 不得自行跳过 fencing 或强行恢复旧 generation。

## 7. 安全与正确性约束

复用和二次开发时必须保留：

1. `owner_token = sha256(run_id:attempt_no:claim_request_id:server_secret)`。
2. 所有 Worker 写操作必须带 `generation + owner_token + idempotency_key`。
3. 旧 generation 影响行数必须为 0，并返回 `FENCE_REJECTED`。
4. `claim_request_id` 重放必须恢复同一授权，不得重复领取。
5. Worker 只能写当前 attempt 的 `worktree_dir` 和 `artifact_dir`。
6. `publish_artifact` 必须现场重读文件并重算 SHA-256。
7. `submit_result` 只进入 `SUBMITTED`，不代表 Codex 已验收。
8. Codex 必须独立重读产物、重跑测试并提交验证证据。
9. 不承诺外部副作用恰好执行一次；无法确认停止的旧执行必须进入恢复核实。
10. 日志不得记录 Prompt 正文、owner token、cookie 或授权头。

## 8. 测试与可靠性自测

### 8.1 单元和协议测试

```powershell
$env:PYTHONPATH = '.'
python -m unittest discover -s test -v
python -m unittest discover -s tests -v
```

### 8.2 R1–R7 可靠性自测

该脚本会创建 TaskGroup、WorkerRun、attempt 目录并修改租约，必须使用独立测试数据库：

```powershell
$env:ORCHESTRATION_DB = 'D:\Temp\orchestration-selftest.db'
$env:PYTHONPATH = '.'

python -c "from orchestration_mcp.core import OrchestrationEngine; e=OrchestrationEngine(); e.close()"
python tools\qoder_reliability_selftest.py
```

不要直接对生产 `state.db` 运行可靠性自测。

## 9. 当前生产状态与待验证项

截至 2026-11-29：

- Qoder Worker automation 已部署并启用。
- 低 Token 队列 Hook 已切生产。
- 空队列手动和定时运行均验证为 `NO_TASK`，未进入模型。
- 有任务 ALLOW 已在独立探针中验证可以进入模型。
- 生产环境首个真实任务的 `ALLOW → claim_or_resume → 完整执行` 仍待真实任务到达后验证。
- 独立探针 automation 已停用。

## 10. 已知限制与风险

1. **空队列 automation 显示 failed。**  
   Qoder 当前会把 `continue:false` 记为失败，但有限次数观察中仍保持 enabled。

2. **长期失败阈值未知。**  
   尚未验证连续大量空轮后 Qoder 是否会自动停用 automation。

3. **预检与 claim 有竞态。**  
   Hook 放行后任务可能被其他执行器领取，最终以 Worker MCP 返回为准。

4. **v1.1.0 liveness 未完全对齐。**  
   Qoder Worker 和队列预检尚未覆盖 `UNVERIFIABLE` 自动恢复。

5. **版本文档不一致。**  
   复用前以代码、数据库元数据和实测为准，不要只按某一份 Markdown 判断版本。

6. **只支持同机本地 SQLite。**  
   不要通过网络盘共享 SQLite；跨电脑部署需要重新设计传输和协调层。

7. **MCP 配置变更需要新会话。**  
   修改 `.mcp.json` 后必须新开 Qoder 专用会话。

8. **GUI 外部写入不受 fencing 保护。**  
   fencing 只约束 MCP 写入，不能防止人或其他进程直接改文件。

9. **Watcher 是可选脚本。**  
   `orchestration_watcher.py` 当前含硬编码路径，跨电脑使用前必须修改或不用。

## 11. 回滚

### 回滚低 Token Hook

1. 删除 `.qoder/settings.local.json`。
2. 移除 automation Prompt 首行 `[QODER-WORKER-AUTOMATION]`。
3. 保留 Worker MCP 和原 15 步执行语义。

回滚后恢复为“每轮先启动模型，再调用 MCP 查询队列”。

### 停用 Worker

在 Qoder Desktop 禁用对应 automation 即可。不要通过删除数据库或手工修改运行状态来模拟停用。

## 12. 新电脑验收清单

- [ ] Python 3.10+ 可用，项目测试全部通过。
- [ ] Codex 侧成功初始化新的 `state.db` 和 `server_secret`。
- [ ] 权威库为 `schema_version=1`、`protocol_version=1.1.0`。
- [ ] Codex MCP 能看到 8 个编排工具。
- [ ] Qoder 新会话能看到 9 个 Worker 工具。
- [ ] `.mcp.json`、Hook 和证据目录路径全部改为新电脑路径。
- [ ] 空队列 automation 记录 `NO_TASK`，transcript 无模型 turn。
- [ ] 空队列失败后 automation 仍保持 enabled。
- [ ] 首个真实任务验证 `ALLOW → claim_or_resume → 执行 → 提交`。
- [ ] Codex 已独立验收，不采信 Worker 自报完成。
- [ ] 已确认是否接受当前 v1.1.0 liveness 未完全对齐的风险。

## 附录 A：当前生产 automation Prompt

```text
[QODER-WORKER-AUTOMATION]
你是 qoder 的正式桌面执行器，不是协调者。只在 qoder-worker MCP 返回的 worktree 和 artifact_dir 内工作，不修改其他项目文件，不读取 ZCode 或 WorkBuddy 的答案与产物。证据日志：D:\Code\orchestration-mcp\probe\qoder\evidence\production-automation.log。

每轮步骤：
1. 用 Bash 获取 UTC 时间和随机后缀，生成唯一 CLAIM_ID。
2. 调用 qoder-worker.claim_or_resume：worker_id=qoder，claim_request_id=CLAIM_ID，worker_instance_id=QODER-GUI-<UTC时间>。
3. 向证据日志追加一行：UTC、CLAIM_ID、status、run_id、generation、attempt_no、checkpoint_phase、answered_decision。绝不记录 owner_token。
4. status=NO_TASK、BUSY 或 RECONCILING：记录后立即结束本轮，不做其他动作。
5. claim 工具 isError：记录 error.code/message 后结束，不伪造成功。
6. 成功领取后读取 task、acceptance_spec、checkpoint、pending_decisions。只在 worktree 写代码、测试和普通文件；只在 artifact_dir 放待发布产物；绝不越界、绝不改验收标准。
7. 完成一个有限工作单元后：checkpoint 保存 phase、next_step、已完成文件与哈希，然后 yield，结束本轮。
8. 可重试错误（网络抖动、短暂工具失败）：checkpoint 记录错误与下次步骤，然后 yield；不得无限重试。
9. 确定无法继续（输入缺失、依赖失败、验收标准无法满足）：调用 report_failure(reason,error_code,details) 后结束；不静默 yield、不自行降级、不伪造产物。
10. 需要 Codex 决策：调用 request_decision(kind=QUESTION 或 APPROVAL, question=<具体问题>, context/action)，记录 decision_id，然后 yield 结束。下一轮 claim 会返回已回答决策，按答案继续，不自行假设。
11. 产物完成：重新读取文件字节计算实际 sha256，调用 publish_artifact(name,path,sha256)，再 checkpoint 记录 artifact_id/hash。
12. 全部完成且自测通过：调用 submit_result，changed_files 只列真实修改，artifacts 使用实际 sha256，worker_tests 列实际命令和退出码。submit 后结束。
13. 收到 FENCE_REJECTED、TERMINAL_REJECTED、CANCELLED_REJECTED：不强行重写，记录后结束，等待 Codex。
14. 响应丢失时只能使用完全相同的 claim_request_id 或 idempotency_key 和参数重放一次，不创建重复决策或重复结果。
15. 每轮结束前确认租约已释放：已 yield、已 report_failure 或已 submit_result。
```

使用前把证据日志路径替换为新电脑实际路径。
