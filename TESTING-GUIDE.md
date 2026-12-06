# 新电脑验收测试指南

在另一台电脑上验证 Python 安装、编排 MCP、Qoder Worker MCP 和 ZCode Worker MCP。自动化测试覆盖 MCP 与 SQLite 协议，桌面会话和定时触发需要在各客户端执行实际验收。

## 前置条件

- Windows，PowerShell 7（pwsh）
- Python ≥ 3.10（代码使用了 `X | None` 语法）
- Node.js 24（运行 ZCode Worker 测试）
- Git
- 可访问 GitHub（clone 用）

## 1. Clone 与环境准备

```powershell
git clone https://github.com/alpsmonkey/desktop-agent-orchestra.git
cd desktop-agent-orchestra
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .
python tools/smoke_installed_mcp.py
python -m pip install 'pytest>=9,<10'
```

安装验证会从临时目录启动两个已安装的 MCP 入口，给两端发送 `initialize`。两条输出都应显示 `MCP initialize passed`。

## 2. 单元测试

```powershell
python -m pytest tests workers/qoder/tests -q
node --test workers/zcode/test/worker.test.mjs
```

Python 和 Node 测试均应无失败。Python 测试会分别启动两个 Qoder 或 ZCode MCP 进程，检查竞争领取、进程被终止后的恢复、检查点保留和旧租约拒绝。

## 3. 一致性测试（Worker 黑盒契约）

```powershell
python conformance/conformance.py --worker-cmd qoder-worker-server
python conformance/conformance.py --worker-id zcode --worker-cmd "node workers/zcode/src/server.mjs"
```

两次运行均应输出 `passed: 14  failed: 0`。下表列出覆盖的契约点。

| 用例 | 验证什么 |
|------|----------|
| initialize returns the current protocol_version | MCP 握手报告当前编排协议版本 |
| claim returns run_id | 领取返回正确的 run |
| claim carries guide and guide_version | claim 响应带指南正文和对应版本 |
| claim carries context_policy | claim 响应带反污染声明 |
| old token rejected as FENCE_REJECTED | 过期令牌被拒 |
| checkpoint accepted | 正常检查点 |
| checkpoint idempotent replay | 幂等重放返回相同结果 |
| decision created | 决策请求建立 |
| codex answered decision | Codex 端回答生效 |
| artifact hash mismatch rejected | 产物哈希不符被拒 |
| artifact with correct hash accepted | 产物正确入库 |
| submit accepted with manifest_hash | 提交返回清单哈希 |
| submit idempotent replay | 重复提交返回相同哈希 |
| terminal write rejected | 终态后写入被拒 |

## 4. 编排 MCP 启动自检

```powershell
$env:ORCHESTRATION_DB = Join-Path ([System.IO.Path]::GetTempPath()) "orchestra-test-$([guid]::NewGuid()).db"
orchestration-server
```

看到 stderr 输出以下 banner（stdout 保持安静）后按 Ctrl+C 结束：

```
orchestration-mcp server started, protocol_version=1.1.0, schema_version=1
```

验收：banner 的版本号是 `1.1.0`（读取自 `protocol/VERSION`，不是写死的）。

## 5. Worker MCP 启动自检

```powershell
qoder-worker-server
```

看到 stderr 输出以下 banner 后按 Ctrl+C 结束：

```
qoder-worker-mcp server started, protocol_version=1.1.0, schema_version=1
```

沿用第 4 步的 PowerShell 会话和临时库路径。若报告 `DB_NOT_INITIALIZED`，先启动一次 `orchestration-server`，看到启动信息后退出，再启动 Worker。

## 6. 数据库初始化与读取 smoke

```powershell
python -c "from orchestration_mcp.core import OrchestrationEngine; e = OrchestrationEngine(); e.close(); print('orchestrator DB ready')"
@'
import os
import sqlite3
from pathlib import Path

with sqlite3.connect(Path(os.environ["ORCHESTRATION_DB"]).resolve().as_uri() + "?mode=ro", uri=True) as conn:
    print("tables:", [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")])
    print("guide and versions:", conn.execute("SELECT key, length(value) FROM schema_meta WHERE key LIKE 'worker_guide%' OR key LIKE '%version'").fetchall())
'@ | python -
```

验收：
- 第一条输出 `orchestrator DB ready`
- 第二条表列表包含 `schema_meta`、`task_groups`、`worker_runs`、`attempts`、`leases`、`events`、`decision_requests`、`decision_answers`、`artifacts`、`result_manifests`、`server_secrets` 等核心表
- `schema_meta` 里有 `worker_guide` 和 `worker_guide_version` 两行（证明指南已写入库）

## 7. MCP 配置生成

```powershell
python tools/gen_mcp_config.py --print
```

验收：输出 JSON 中路径是**本机**路径（如 `E:\...\desktop-agent-orchestra`），且 `ORCHESTRATION_DB` 指向 `%USERPROFILE%\.orchestration\state.db`。确认无误后写入真实配置：

```powershell
python tools/gen_mcp_config.py
```

然后检查 `.mcp.json` 已生成且 `git status` 里不出现它（被 `.gitignore` 忽略）。

## 8. Watcher 自检

```powershell
$env:ORCHESTRATION_HOME = "$env:TEMP\orchestra-watch"
Remove-Item Env:ORCHESTRATION_DB
python -c "import os, importlib.util; spec = importlib.util.spec_from_file_location('w', 'tools/orchestration_watcher.py'); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); print('DB:', m.DB_PATH); print('STATUS:', m.STATUS_PATH); print('EVENTS:', m.EVENTS_PATH)"
```

验收：三个路径都在 `$env:TEMP\orchestra-watch` 下，不是 `C:\Users\<别人>\.orchestration`，说明环境变量生效、没有写死路径。

## 9. 汇总清单

| # | 项目 | 预期 |
|---|------|------|
| 1 | `python -m pip install .` | 两个已安装入口通过 MCP 握手 |
| 2 | Python、Node 与跨进程恢复测试 | 全部通过 |
| 3 | Qoder、ZCode 一致性测试 | 每端 14 项通过 |
| 4 | 编排 MCP banner | protocol_version=1.1.0 |
| 5 | Worker MCP banner | protocol_version=1.1.0 |
| 6 | 数据库表与 guide 行 | 核心表齐全，`worker_guide` 存在 |
| 7 | `gen_mcp_config.py` | 路径是本机路径 |
| 8 | Watcher 环境变量路径 | 指向临时目录 |

桌面验收时，在各客户端挂载 Worker MCP 后新建专用会话，启用定时 automation。分别观察空队列跳过、自动领取、检查点续跑、提交产物和 Codex 验收。
