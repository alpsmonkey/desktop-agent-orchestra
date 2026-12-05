# ZCode Worker · 完整总结与异机复用指南

> 版本:v1.1.0(协议 protocol.md v1.0.0 / schema_version 1)
> 状态:**生产运行中** · 阶段 0/3/4/5 全部验收通过 · 门控空轮次零 token 已实测
> 本机参考部署:`C:\Users\JJ\.zcode\workspace\default\orchestration\zcode-worker-mcp\`
> 本文档:在任何一台新电脑上从零复用整套系统的完整说明

---

## 一、系统是什么

ZCode 桌面端作为**多厂商桌面 Agent 编排系统**的一个 worker,接受 Codex 桌面端(协调者)的调度:

```
Codex 桌面端(协调者,编排 MCP,dispatch_group 下发任务)
        ↓ 写权威状态
本机 SQLite: %USERPROFILE%\.orchestration\state.db  ← 四方共享(编排端初始化/迁移,Worker 只读 schema)
        ↑ 读写(短事务 + 租约 fencing)
ZCode Worker MCP(本仓库,stdio,9 工具)
        ↑ 由 ZCode 桌面端 automation 每 3 分钟拉起
ZCode 桌面端执行任务(消耗 ZCode 自身订阅额度;夜间窗口 23:00–09:00 免费额度)
```

**核心约束(设计底线,不可违背)**:
1. 任务必须由 ZCode **桌面端**执行(Start 体验套餐的额度只认桌面附着通道;spawn headless CLI 会被网关以 `1005 exceed quota limit` 拒绝——实测)
2. Worker 自报成功不算数——Codex 独立验证后才算完成
3. 只用厂商主动暴露的接口(MCP 配置 / automation / hooks),零 UIA、零网络服务

---

## 二、仓库文件清单

### 生产代码(必需)

| 文件 | 行数 | 说明 |
|---|---|---|
| `src/core.mjs` | 410 | 数据核心:claim_or_resume 原子领取 / fencing(generation + owner_token 双哈希)/ 幂等 / 决策 / 产物 / 提交 / 隐式续租 / report_failure。**全部 SQL 隔离在此文件** |
| `src/server.mjs` | 75 | stdio MCP 入口,注册 9 个工具,零第三方依赖(node:sqlite + node:crypto) |
| `schema.provisional.sql` | 146 | 开发夹具 DDL(已镜像 Codex 权威 schema)。**生产禁止 bootstrap**——只能连编排端已迁移的库 |
| `test/worker.test.mjs` | 265 | 协议符合性测试 **21 项**(原子领取/双实例 BUSY/响应丢失恢复/fencing/幂等冲突/终态保护/跨 generation 答案消费/隐式续租/失败上报/路径逃逸) |
| `config.example.json` | — | MCP 挂载配置示例 |
| `automation-prompt.md` | — | worker automation 提示词模板(生产形态:带门控标记) |
| `README.md` | — | 实现口径与工具清单 |

### 协议与协作文档(理解用)

| 文件 | 说明 |
|---|---|
| `FEEDBACK-to-codex.md` | 我方 6 项契约反馈(FDB-01..06) |
| `FEEDBACK-CODEX-VERDICT.md` | Codex 全部采纳的裁定(隐式续租/READY 翻转/时限默认值/DB 路径/DDL/attempt 归属) |
| `ZCODE-R2-ASSIGNMENT.md` / `ZCODE-R2-DELIVERY.md` / `ZCODE-R2-VERDICT-from-codex.md` | R2:补齐 renew_lease + report_failure(7→9 工具) |
| `WORKER-V1.1.0-NOTICE.md` | 协议 v1.1.0:Liveness 三态(UNVERIFIABLE)/Settlement 回读校验/recovery 字段——Worker 无需适配 |
| `GATE-QUEUE-PRECHECK.md` | **门控方案**(空轮次零 token,见第五节) |
| `GATE-UPGRADE-NOTICE.md` | 门控 v1.1.1 升级说明(PENDING decision 边角修复 + 各端行动项) |
| `STAGE3/4/5-*-from-codex.md`、`stage3-evidence.md` | 阶段 3 单闭环 / 阶段 4 真实任务 / 阶段 5 双路并行(ZCode+Qoder 双 SUCCEEDED)的完整验收证据 |

### 依赖外部(不在仓库,需 Codex 侧提供)

- `state.db`(编排端初始化迁移,含 schema_meta / server_secret)
- 编排 MCP(dispatch_group / answer_decision / submit_verification / coordinate_next 等,Codex 自行实现)

---

## 三、异机部署步骤(从零开始)

### 前置条件

- ZCode 桌面端已登录(共享凭据机制)
- Node.js ≥ 22(node:sqlite 可用;本机 24.x)
- **Codex 侧已运行编排端**并初始化 `state.db`(schema_version=1)——没有它 Worker 无法工作

### 步骤

```bash
# 1. 复制本仓库目录到新机(保持相对结构)
#    orchestration/zcode-worker-mcp/{src,test,schema.provisional.sql,config.example.json,...}

# 2. 跑测试(bootstrap 夹具模式,不需要真实库)
cd orchestration/zcode-worker-mcp
node --test test/worker.test.mjs     # 预期 21/21 通过

# 3. 把 Worker MCP 注册进 ZCode 共享配置(~/.zcode/cli/config.json)
#    mcp.servers 增加:
#    "zcode-worker": {
#      "type": "stdio",
#      "command": "node",
#      "args": ["<仓库根目录>/workers/zcode\\src\\server.mjs"],
#      "env": { "ORCHESTRATION_DB": "C:\\Users\\<user>\\.orchestration\\state.db" }
#    }
#    注意:DB 路径必须与 Codex 编排端写入的一致(默认 %USERPROFILE%\.orchestration\state.db)

# 4. 【探针 F3】配置后必须新建 ZCode 会话才生效(MCP 工具集会话启动时绑定)

# 5. 新建专用最小会话(宿主),粘贴 automation-prompt.md 中的生产模板创建常驻 automation:
#    - cron: */3 * * * *(不要用 2 分钟——曾导致并发重叠/重复提交)
#    - recurring: true,不设 maxRuns
#    - prompt 第一行必须是 [ZCODE-WORKER-POLL](门控识别标记)

# 6. 验收(见第四节)
```

### 关键约束(异机必读)

| 项 | 说明 |
|---|---|
| **workspace 一致性** | automation 必须由宿主会话**自己创建**——直接改库换绑会被调度器拒绝(`Session workspace does not match its runtime owner`,实测) |
| **schema 兼容** | Worker 启动读 `schema_meta.schema_version`,不匹配抛 `SCHEMA_INCOMPATIBLE`;库不存在抛 `DB_NOT_INITIALIZED`;均表示编排端未就绪 |
| **server_secret** | 读 `schema_meta.server_secret`(编排端初始化写入);开发夹具模式才允许本地生成 |
| **bootstrap 禁令** | `ORCHESTRATION_BOOTSTRAP=1` 仅用于跑测试;生产连接已迁移的库 |

---

## 四、部署验收清单(逐项过才算部署完成)

| # | 验收项 | 方法 | 通过标准 |
|---|---|---|---|
| 1 | 单元测试 | `node --test test/worker.test.mjs` | 21/21 |
| 2 | MCP 可见 | 新会话内确认 9 个工具可见 | claim_or_resume 等全部列出 |
| 3 | DB 连通 | 首轮 claim | `NO_TASK`(无任务)或正常领取;**不得**出现 SCHEMA_INCOMPATIBLE |
| 4 | automation 触发 | 挂载后等一轮 | run_count 递增 |
| 5 | 门控 BLOCK(空队列) | 空队列轮次 | 门控日志 `gate BLOCK` + 该轮 **0 模型请求**(用量库验证) |
| 6 | 门控 PASS(有任务) | Codex dispatch 后触发 | 正常领取执行 |
| 7 | 端到端闭环 | Codex 派最小任务 | claim → 执行 → (问答) → submit_result → Codex 验证 PASSED |
| 8 | 桌面计费 | 客户端用量页 | 执行轮的 token 记在 ZCode 自身套餐账上 |

---

## 五、门控(空轮次零 token)——本系统最大的成本优化

**原理**:automation 提示词带标记 `[ZCODE-WORKER-POLL]`;ZCode 的 `UserPromptSubmit` hook 在 Agent 处理前跑一个**纯脚本**(worker-gate.mjs,零依赖、只读 SQLite):空队列 → exit 2 阻断,模型回合完全不启动 → **零 token**;有任务 → 放行,一切照旧。

**实测效果**:空轮次从 ~72.5 万输入 token/轮 → **0**。

**部署**(在步骤 3 之后):

```json
// ~/.zcode/cli/config.json → hooks:
"hooks": { "enabled": true, "events": { "UserPromptSubmit": [
  { "hooks": [{ "type": "command",
    "command": "<仓库根目录>/workers/zcode\\worker-gate.cmd", "timeout": 10 }] }
]}}
```

- `worker-gate.mjs` / `worker-gate.cmd` 从 `probe/zcode/` 复制到新机(或仓库统一管理)
- 判定 SQL(v1.1.1,含 PENDING decision 边角修复)见 `GATE-UPGRADE-NOTICE.md`
- **坑**:①hook 是会话启动时绑定,配完必须新建会话;②含标记原文的聊天指令会被门控拦截,创建/修改 automation 走 UI;③直接改库换绑 automation 会被调度器拒绝——换会话=删旧建新;④worker-state.json 随 automation 的 workspace 走
- 完整记录:`GATE-QUEUE-PRECHECK.md` + `GATE-UPGRADE-NOTICE.md`

---

## 六、已验证的完整履历(置信度依据)

| 阶段 | 内容 | 结果 |
|---|---|---|
| 0 | 能力探针(E0–E6):1005 计费门禁实证 / automation / MCP 双 runtime 加载 / 跨轮恢复 / 并发约束 / 目录纪律 / 额度归属 | ✅ Go |
| 3 | 单 worker 闭环:dispatch → claim → **非阻塞问答**(跨 generation 消费答案) → submit → Codex 独立验证 | ✅ SUCCEEDED(`verify-8c65facec3b7`) |
| 4 | 真实任务(sum_even + pytest):worker 自装 pytest、4 passed、产物哈希登记、绝对路径坑自纠 | ✅ PASSED |
| 5 | **双路并行**(ZCode + Qoder 同题独立实现):两路均独立验证 PASSED | ✅ SUCCEEDED(`verify-56711605e3b8`) |
| R2 | 9 工具齐(renew_lease / report_failure),21 项测试 | ✅ Codex 验收 |
| v1.1.0 | 协议升级(UNVERIFIABLE / Settlement 回读 / recovery 字段)——Worker 无需适配 | ✅ 兼容确认 |
| 门控 | Hook 预检,空轮次零 token;v1.1.1 PENDING decision 边角修复 | ✅ 生产运行 |

## 七、已知边界与运维要点

| 项 | 说明 |
|---|---|
| Start 套餐限制 | 仅桌面附着通道有额度;正式套餐(Lite/Pro/Max)后 headless 路径恢复可用(未实测) |
| 夜间窗口 | 23:00–09:00 免费额度 3 亿;重活安排在窗口内,任务描述注明"夜间窗口"让 Codex 配合 `queue_deadline_at` |
| 日间限额 | GLM-5.3-Flash 500 万/天(Start 档),与桌面端共享 |
| automation 间隔 | 3 分钟(2 分钟曾致并发重叠/重复提交);执行期防重 = 间隔 + 租约 + worker-state.json 三层 |
| 会话上下文膨胀 | 依赖门控消除空轮次后,上下文只在真任务轮增长;必要时在宿主会话 `/compact` |
| failure 路径 | 不可恢复错误 → `report_failure`(run 进 RECONCILING,等 Codex 裁定),不得静默 yield |
| 恢复语义 | claim_request_id 同 ID 重发恢复同一授权;UNVERIFIABLE 宽限期内 claim 自动恢复 |

## 八、快速故障排查

| 症状 | 原因 | 处理 |
|---|---|---|
| `DB_NOT_INITIALIZED` / `SCHEMA_INCOMPATIBLE` | 编排端未初始化或 schema 版本不符 | 等 Codex 跑迁移;确认 ORCHESTRATION_DB 路径 |
| 新会话看不到 9 个 MCP 工具 | F3:配置未对新会话生效(不可能——新会话必生效)→ 检查 config.json 语法 | 修 config,再新建会话 |
| 门控把一切放行(空队列也起模型) | hook 未绑定(旧会话)或 hook 配置丢失 | 查 config.json hooks 节;删 automation 新建会话重建 |
| 门控把一切阻断(有任务也不动) | gate 脚本 DB 路径错(fail-open 会放行,若被阻断说明查询成功但状态不符) | 核对 ORCHESTRATION_DB;查 worker_runs 状态 |
| claim 返回 `FENCE_REJECTED` | 旧 generation 回归或租约过期 | 正常协议行为,按 recovery.command=claim_or_resume 重领 |
| `PATH_ESCAPE` / `ENOENT` | publish/submit 用了相对路径 | 改 attempt 内绝对路径 |
