# 新电脑验收测试指南

目标：在另一台电脑上验证本仓库能装起来、测试全绿、编排 MCP 和 Worker MCP 都能启动。全程不需要真实 GUI Agent 参与。

## 前置条件

- Windows，PowerShell 7（pwsh）
- Python ≥ 3.10（代码使用了 `X | None` 语法）
- Git
- 可访问 GitHub（clone 用）

## 1. Clone 与环境准备

```powershell
git clone https://github.com/alpsmonkey/desktop-agent-orchestra.git
cd desktop-agent-orchestra
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

验收：`pip install -e .` 无报错；`orchestration-server --help` 不再报"找不到命令"（console script 已注册）。

## 2. 单元测试

```powershell
python -m pytest tests workers/qoder/tests -q
```

验收：**98 passed, 6 subtests passed**，0 failed。

## 3. 一致性测试（Worker 黑盒契约）

```powershell
python conformance/conformance.py --worker-cmd "python workers/qoder/run_worker_server.py"
```

验收：末尾输出 `passed: 14  failed: 0`，全部 PASS。它验证的契约点：

| 用例 | 验证什么 |
|------|----------|
| initialize returns protocol_version | MCP 握手带协议版本 |
| claim returns run_id | 领取返回正确的 run |
| claim carries guide_version | claim 响应带指南版本 |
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
$env:ORCHESTRATION_DB = "$env:TEMP\orchestra-test.db"
python orchestrator_run_server.py
```

看到 stderr 输出以下 banner（stdout 保持安静）后按 Ctrl+C 结束：

```
orchestration-mcp server started, protocol_version=1.1.0, schema_version=1
```

验收：banner 的版本号是 `1.1.0`（读取自 `protocol/VERSION`，不是写死的）。

## 5. Worker MCP 启动自检

```powershell
$env:ORCHESTRATION_DB = "$env:TEMP\orchestra-test.db"
$env:PYTHONPATH = (Get-Location).Path + ';workers\qoder'
python workers/qoder/run_worker_server.py
```

看到 stderr 输出以下 banner 后按 Ctrl+C 结束：

```
qoder-worker-mcp server started, protocol_version=1.1.0, schema_version=1
```

注意：如果用第 4 步的临时库，先手动把它初始化（跑一次第 2 步测试或第 6 步 smoke 都会建表）。Worker 不建表，库不存在会报 `DB_NOT_INITIALIZED`，这是预期行为，说明 Worker 严格遵守"不自行建表"。

## 6. 数据库初始化与读取 smoke

```powershell
python -c "from orchestration_mcp.core import OrchestrationEngine; e = OrchestrationEngine(); e.close(); print('orchestrator DB ready')"
python -c "import sqlite3; c = sqlite3.connect(r'%USERPROFILE%\.orchestration\state.db'); print('tables:', [r[0] for r in c.execute('select name from sqlite_master where type=""table"" order by name')])"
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
python -c "import os, importlib.util; spec = importlib.util.spec_from_file_location('w', 'tools/orchestration_watcher.py'); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); print('DB:', m.DB_PATH); print('STATUS:', m.STATUS_PATH); print('EVENTS:', m.EVENTS_PATH)"
```

验收：三个路径都在 `$env:TEMP\orchestra-watch` 下，不是 `C:\Users\<别人>\.orchestration`，说明环境变量生效、没有写死路径。

## 9. 汇总清单

| # | 项目 | 预期 |
|---|------|------|
| 1 | `pip install -e .` | 成功，console scripts 注册 |
| 2 | 单元测试 | 98 passed |
| 3 | 一致性测试 | 14 passed |
| 4 | 编排 MCP banner | protocol_version=1.1.0 |
| 5 | Worker MCP banner | protocol_version=1.1.0 |
| 6 | 数据库表与 guide 行 | 核心表齐全，`worker_guide` 存在 |
| 7 | `gen_mcp_config.py` | 路径是本机路径 |
| 8 | Watcher 环境变量路径 | 指向临时目录 |

9 项全部通过，说明仓库在这台电脑上完整可用。

## 已知注意事项

- 第 5 步如果用全新的空库路径启动 Worker，会看到 `DB_NOT_INITIALIZED`。这不是 Bug，是协议设计：Worker 不建表。想跑 Worker banner，先用第 6 步第一条命令把库初始化。
- 全部测试和自检都只读本机文件库，不联网、不启动 GUI、不抢占桌面。
- 这台电脑的 `C:\Users\<用户名>\.orchestration\state.db` 是全新数据库，会自动生成新的 `server_secret`，与原电脑的租约互不影响。
