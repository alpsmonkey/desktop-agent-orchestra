# Codex 桌面 Agent 编排项目 · 完整总结（跨电脑复用版）

> 生成日期: 2026-11-29 · 状态: 生产运行中
> 一句话: Codex 桌面端作为唯一协调者，通过共享 SQLite 队列向多个 GUI Agent（Qoder/ZCode）下发任务；各 GUI 用自建 Worker MCP + automation 轮询领取执行，用 Hook 门控消灭空轮 token 消耗。

---

## 一、架构总览

Codex Desktop（编排 MCP 服务端，8 工具）作为唯一协调者下发任务；Qoder 与 ZCode 各自实现 Worker MCP（9 工具）+ 常驻 automation 轮询共享 SQLite 队列领取执行；三个端通过同一个权威数据库交换状态。WorkBuddy 因 automation strict MCP config 屏蔽 user scope，阶段 0 判定 No-Go，未接入。

**核心设计原则**

- Codex 只写编排 MCP，Worker MCP 由各 GUI 端自建自维护
- 协议语义冻结在 protocol.md，变更集中由 Codex 裁定
- 唯一权威状态 = 共享 SQLite；无中心服务、无网络依赖
- 所有跨端写操作走 fencing（generation + owner_token）+ 幂等键
- Worker 空轮零 token：UserPromptSubmit Hook 在模型启动前做只读 SQLite 预检

---

## 二、组件清单与文件路径

### 2.1 编排端（Codex Desktop 侧，目录 orchestration-mcp）

| 文件 | 作用 |
|---|---|
| orchestration_mcp/db.py | SQLite schema、迁移、SCHEMA_VERSION=1、PROTOCOL_VERSION=1.1.0 |
| orchestration_mcp/core.py | 编排核心事务逻辑（8 工具实现 + fencing） |
| orchestration_mcp/server.py | stdio JSON-RPC MCP 服务器 + 工具 schema |
| orchestrator_run_server.py | 启动入口，stderr 输出 banner |
| protocol.md | 协议权威文档 v1.0.0（冻结） |
| protocol-v1.1.0-draft.md | v1.1.0 改进草案（Orca 借鉴，已部分落地） |
| orchestration_watcher.py | 60s 只读轮询，写 watcher-status.json / watcher-events.log |
| tests/ | 编排端 42 项测试（原 35 + v1.1.0 新增 7） |
| WORKER-V1.1.0-NOTICE.md | v1.1.0 协议变更通知（给 Worker 端） |

### 2.2 Qoder Worker 端（与编排端同仓）

| 文件 | 作用 |
|---|---|
| workers/qoder/qoder_worker_mcp/core.py | Qoder Worker 核心（9 工具） |
| workers/qoder/qoder_worker_mcp/server.py | Qoder Worker stdio MCP 服务器 |
| run_worker_server.py | 启动入口 |
| .mcp.json | Qoder 项目级 MCP 注册（指向 run_worker_server.py） |
| automation-prompt.md | Qoder automation 提示词模板（首行带 [QODER-WORKER-AUTOMATION] 标记） |
| .qoder/settings.local.json | Qoder Hook 配置（UserPromptSubmit → qoder_queue_gate.py） |
| tools/qoder_queue_gate.py | Qoder 空轮门控脚本（只读 SQLite，fail-open） |
| tests/ | Worker 端测试（core + server + gate = 41 项） |
| QODER-QUEUE-GATE-UPGRADE.md | Qoder 门控升级说明 |

### 2.3 ZCode Worker 端（目录 zcode-worker-mcp）

| 文件 | 作用 |
|---|---|
| src/core.mjs | ZCode Worker 核心（Node.js, 9 工具） |
| src/server.mjs | ZCode Worker stdio MCP 服务器 |
| ~/.zcode/cli/config.json | ZCode 全局 MCP + Hook 配置 |
| probe/zcode/worker-gate.mjs | ZCode 空轮门控脚本（node:sqlite 只读，exit 2 阻断） |
| probe/zcode/worker-gate.cmd | Windows cmd 启动器 |
| automation-prompt.md | ZCode automation 提示词模板（带 [ZCODE-WORKER-POLL] 标记，3 分钟间隔） |
| GATE-UPGRADE-NOTICE.md | ZCode 门控升级说明（含踩坑记录） |
| tests/ | Worker 端测试（21 项） |

### 2.4 共享权威数据库

路径: C:\Users\<user>\.orchestration\state.db（环境变量 ORCHESTRATION_DB 可覆盖）

schema_meta 当前值:

    schema_version=1
    protocol_version=1.1.0
    lease_ttl_ms=600000          （10 分钟租约）
    attempt_budget_ms=3600000    （1 小时 attempt 预算）
    poll_interval_ms=30000
    unverifiable_grace_ms=300000 （5 分钟失联宽限）
    server_secret=<64位hex>      （fencing token 派生密钥）

核心表: task_groups / worker_runs / attempts / leases / events / decision_requests / decision_answers / artifacts / result_manifests / verification_records / idempotency_records / coordinator_ticks / coordinator_leases / server_secrets / reconcile_decisions

---

## 三、协议核心概念

### 3.1 状态机

    Attempt:   PENDING → RUNNING → WAITING_CODEX → READY → RUNNING → SUBMITTED(终态)
               任意非终态 → FAILED | CANCELLED | RECONCILING | UNVERIFIABLE
    WorkerRun: PENDING → ... → SUBMITTED | FAILED（attempt FAILED ≠ run FAILED）
    TaskGroup: ACTIVE → VERIFYING → SUCCEEDED | FAILED
               ACTIVE/VERIFYING → CANCELLING → CANCELLED | UNCONFIRMED

### 3.2 Fencing（租约安全）

- claim_or_resume 原子创建新 generation，返回 owner_token
- owner_token = sha256("{run_id}:{attempt_no}:{claim_request_id}:{server_secret}")，服务端只存哈希
- 所有写工具必须携带 run_id, attempt_no, generation, owner_token, idempotency_key
- 服务端校验: generation 匹配 + token 哈希匹配 + 租约未过期未释放
- 带 fencing 的写成功后隐式续租；响应丢失时同 claim_request_id 重发可恢复同一授权

### 3.3 幂等

同 (actor, operation, idempotency_key) 读 idempotency_records.result_json 的 _content_hash：内容哈希一致 → 返回原结果；不一致 → IDEMPOTENCY_CONFLICT。

### 3.4 Settlement 双重确认（v1.1.0 新增）

publish_artifact / submit_result 事务内回读校验哈希一致性，失败返回 SETTLEMENT_VERIFY_FAILED + recovery 指令。

### 3.5 Liveness 三态（v1.1.0 新增）

租约过期 → UNVERIFIABLE（不直接 RECONCILING）；宽限期（unverifiable_grace_ms=300000）内可重新 claim 恢复 RUNNING；宽限到期才由 Codex reconcile_run 决策。

### 3.6 Recovery 命令化（v1.1.0 新增）

错误响应可选 recovery 字段：FENCE_REJECTED → claim_or_resume；SETTLEMENT_VERIFY_FAILED → resubmit_with_same_idempotency_key；TERMINAL_REJECTED → command=null（不可恢复）。

### 3.7 关键错误码

| 错误码 | 含义 |
|---|---|
| FENCE_REJECTED | fencing 校验失败 |
| TERMINAL_REJECTED | run 已终态，拒绝写 |
| CANCELLED_REJECTED | 任务组已取消 |
| IDEMPOTENCY_CONFLICT | 幂等键冲突 |
| SETTLEMENT_VERIFY_FAILED | 提交后回读不一致 |
| NO_CLAIMABLE / BUSY | 无可领取 / 有活跃租约 |
| SCHEMA_INCOMPATIBLE | Worker 与服务端 schema_version 不匹配 |
| DB_NOT_INITIALIZED | 数据库不存在或未初始化 |
| GROUP_NOT_FOUND | 任务组不存在 |
| COORDINATOR_BUSY | 协调租约被占用，等待过期 |

---

## 四、跨电脑部署步骤

### 4.1 前置条件

Windows x64；Python 3.14+（编排端 + Qoder Worker）；Node.js 22+（ZCode Worker，需 node:sqlite 内置模块）；三个 GUI 已安装（Codex Desktop、Qoder、ZCode）；pytest。

### 4.2 部署编排端

    # 1. git clone https://github.com/alpsmonkey/desktop-agent-orchestra.git 到新电脑
    cd <<仓库根目录>（desktop-agent-orchestra）>
    $env:PYTHONPATH = '.'
    # 2. 初始化数据库（首次自动建表）
    python -c "from orchestration_mcp.db import connect, migrate; c = connect(); migrate(c); print('migrated')"
    # 3. 跑测试确认 42/42
    python -m unittest discover -s tests -v
    # 4. 启动验证（banner 应为 protocol_version=1.1.0, schema_version=1）
    python orchestrator_run_server.py

### 4.3 注册到 Codex Desktop

在 Codex MCP 配置加入：

    {
      "mcpServers": {
        "orchestration": {
          "command": "python",
          "args": ["<仓库根目录>\\orchestrator_run_server.py"],
          "env": {
            "PYTHONPATH": "<仓库根目录>",
            "ORCHESTRATION_DB": "C:\\Users\\<user>\\.orchestration\\state.db"
          }
        }
      }
    }

任意项目若需使用编排能力，在该项目根再放一份指向同一 orchestrator_run_server.py 的 .mcp.json 即可。

### 4.4 部署 Qoder Worker

1. 编排端目录已含 Worker（workers/qoder/qoder_worker_mcp + workers/qoder/run_worker_server.py），无需单独复制
2. Qoder 项目根 .mcp.json 指向 run_worker_server.py（env 带 ORCHESTRATION_DB 和 PYTHONPATH）
3. 创建 Qoder automation：专用最小会话，120s 间隔；Prompt 用 automation-prompt.md 模板，首行加 [QODER-WORKER-AUTOMATION]
4. 配置 .qoder/settings.local.json（UserPromptSubmit → qoder_queue_gate.py，timeout 10s）
5. 新建会话（Hook 和 MCP 配置都是会话启动时绑定，旧会话无感）

### 4.5 部署 ZCode Worker

1. 复制 zcode-worker-mcp 目录
2. ~/.zcode/cli/config.json 的 mcp.servers 加 zcode-worker（node server.mjs，env 带 ORCHESTRATION_DB）
3. hooks.events.UserPromptSubmit 加 worker-gate.cmd（timeout 10s）
4. 创建 ZCode automation：专用最小会话，3 分钟间隔；Prompt 首行加 [ZCODE-WORKER-POLL]
5. 新建会话（坑：旧会话不感知 hook/MCP 变更）

### 4.6 部署验证

下发一个测试任务组，观察：Worker automation 首轮空轮时门控日志（Qoder production-queue-gate.jsonl / ZCode worker-gate.log）且该轮无模型调用；有任务时 claim → 执行 → submit → Codex submit_verification → TaskGroup SUCCEEDED。

---

## 五、常用操作流程

### 5.1 下发任务（Codex 侧）

    dispatch_group(
      dispatch_id="<唯一 ID>",
      worker_ids=["qoder"],           # 或 ["zcode"] 或两个都发
      title="任务标题",
      task="完整任务描述（含文件路径、验收标准，自包含）",
      base_repository="<项目根或 attempt 目录>",
      base_commit="当前 commit 或 none",
      acceptance_spec="可客观判定的验收标准",
      attempt_dirs={"qoder": "<Worker 可写的绝对路径>"}
    )

attempt_dirs 语义：Worker 被允许读写的唯一目录。任务若是"在空目录创建新文件"，attempt 目录就是工作区；任务若是"改现有项目"，推荐**片段交付**模式——attempt 目录设为空目录，Worker 把 PowerShell/Python 片段写进去，Codex 负责合并进真实项目（避免跨目录越权）。dispatch 前先 New-Item -Force 创建目录，否则 claim 后立即报 MISSING_WORKTREE_INPUT。

### 5.2 跟踪与验收（Codex 侧）

完整闭环：dispatch_group → Worker 领取（RUNNING）→ Worker 提问（PENDING decision）→ answer_decision → Worker 提交（SUBMITTED）→ get_artifacts 取产物 → Codex 独立验证（跑测试、核对哈希）→ submit_verification(PASSED/FAILED) → 全部通过后 TaskGroup 自动 SUCCEEDED。

常用工具：

    poll_status(task_group_id)      # 看 runs / decisions / verification / unverifiable
    coordinate_next(tick_id)        # 一次看所有组待办（COORDINATOR_BUSY 时等租约过期）
    answer_decision(decision_id, answer, key)
    submit_verification(run_id, attempt_no, verdict, command, exit_code, key)

### 5.3 失败恢复

Worker 报障 → run 进 RECONCILING → Codex reconcile_run：resume_same_attempt（同 attempt 恢复）/ new_attempt_retry（attempt_no+1）/ mark_failed（终态）/ cancel（取消）。租约过期 → 自动进 UNVERIFIABLE → 宽限期内 Worker 重 claim 自动恢复；超时由 Codex 决策。

### 5.4 清理历史数据

把测试残留标记终态，让门控真正静默（生产库当前已是该状态）：

    UPDATE worker_runs SET execution_status='CANCELLED', cancellation_status='CONFIRMED' WHERE <测试任务>;
    UPDATE task_groups SET status='CANCELLED' WHERE <测试组>;
    UPDATE leases SET released_at=<now> WHERE released_at IS NULL AND expires_at < <now>;
    UPDATE decision_requests SET status='CANCELLED' WHERE status='PENDING' AND <测试任务>;

---

## 六、关键坑与注意事项（全部实测踩过）

1. Hook 和 MCP 配置都是会话启动时绑定。部署/修改后必须新建会话；换绑 automation 的唯一正确路径是删旧建新，不能直接改 DB。
2. automation 间隔必须 ≥ 单轮执行时长。2 分钟曾导致并发重叠、重复提交；ZCode 已改 3 分钟。执行期防重靠三层：租约 fencing + 会话内 worker-state.json + 服务端幂等。
3. 含标记的聊天指令会被门控拦截。标记是 includes() 匹配，创建/修改 automation 走 UI，不要在聊天里内嵌标记原文。
4. Worker 的 attempt 目录必须真实存在且可写，否则 claim 后立即报 MISSING_WORKTREE_INPUT。
5. 不要直接修改 server_secret。它是 fencing token 的派生密钥，改了之后所有在途租约 token 全部失效。
6. 空轮在 Qoder 显示为 failed（错误码 48716）是正常现象：是 Desktop 把 continue:false 的 automation 记为 failed，模型并未启动。
7. 门控是预检不是领取。放行后仍可能被其他执行器抢走，最终以 claim_or_resume 返回为准；Worker 不得绕过。
8. 协议变更必须走草案 → 裁定 → 实现 → 下发 → 回归。protocol.md 是冻结契约，Worker 端 schema_version 不匹配即拒绝启动。
9. Codex 永远不采信 Worker 自报完成，必须独立验证后 submit_verification。
10. 不要向生产库写假任务。测试用临时 DB 或测试框架 fixture。
11. Python 内联脚本里别用 chr()/复杂引号转义；Windows PowerShell 传 JSON 给 stdin 时注意编码。

---

## 七、当前状态快照（2026-11-29）

| 项目 | 状态 |
|---|---|
| 编排端 | v1.1.0（schema_version=1），42/42 测试通过，生产运行中 |
| Qoder Worker | 9 工具 + Hook 门控，41/41 测试通过，automation 已部署（120s，revision 4） |
| ZCode Worker | 9 工具 + Hook 门控（exit 2 阻断），21/21 测试通过，automation 已部署（180s） |
| WorkBuddy | 未接入（automation strict MCP config 屏蔽 user scope，No-Go） |
| 生产库 | 0 可领取 run / 0 未释放租约 / 0 PENDING decision；39 CANCELLED / 10 SUCCEEDED 组 |
| 真实业务验证 | Excel 分列函数双路并行 SUCCEEDED；Bridge 体积优化双路片段交付 SUCCEEDED（bridge 87.8→79.49 MB，MSI 68.4→63.68 MB） |
| Watcher | 60s 只读轮询，写 watcher-status.json / watcher-events.log |

## 八、协议演进记录

| 版本 | 内容 | 状态 |
|---|---|---|
| v1.0.0 (schema 1) | 初始协议：8+9 工具、fencing、幂等、状态机 | 冻结生效 |
| v1.1.0 (schema 1) | Settlement 双重确认 + UNVERIFIABLE 三态 + recovery 命令化（Orca 借鉴）；Blocking decision gate 暂缓 | 编排端已实现，Worker 兼容无需改动 |
| 门控 v1.0→v1.1 | UserPromptSubmit Hook 空轮预检（Qoder python / ZCode node） | 双端生产运行，协议零改动 |

## 九、后续可选增强

1. poll_status 真长轮询（当前 timeout_ms 是 100ms 间隔轮询 SQLite，可改阻塞等待新事件）
2. ZCode 门控加管理放行标记 [GATE-SUSPEND]（运维窗口用）
3. 编排端 Web UI / 通知推送（watcher 事件实时可见）
4. WorkBuddy 接入（需先解决 automation strict MCP config 限制）
5. attempt 目录 git worktree 隔离（直接工作模式下提供回滚点）

## 十、复用打包清单

整目录复制：

    desktop-agent-orchestra/    # 编排端 + Qoder Worker + 一致性测试
    zcode-worker-mcp/         # ZCode Worker
    probe/zcode/worker-gate.mjs + worker-gate.cmd   # ZCode 门控脚本

新电脑需要重建的配置（含机器特定路径）：

1. Codex MCP 配置（指向 orchestrator_run_server.py）
2. Qoder 项目 .mcp.json（指向 run_worker_server.py）
3. Qoder .qoder/settings.local.json（Hook 指向 qoder_queue_gate.py）
4. ZCode ~/.zcode/cli/config.json（MCP server + UserPromptSubmit hook）
5. 两个 automation（专用最小会话 + 标记首行 + 轮询间隔）
6. 首次运行编排端 migrate 初始化数据库

> 注：server_secret 不迁移。新库由 ensure_server_secret() 自动生成新密钥，两端 Worker 读取 schema_meta.server_secret 自动对齐，无需手工同步。
