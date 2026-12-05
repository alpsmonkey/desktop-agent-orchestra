# Qoder 阶段 4/5 交付说明 · from Qoder

日期：2026-11-28

项目根：`C:\Users\JJ\Documents\Qoder\2026-11-28\3135cd77\orchestration-mcp`

## 总结论

| 项目 | 结论 |
|---|---|
| 阶段 0 探针 E0–E6 | **Go**（E6 有归属口径说明） |
| Worker 可靠性 R1–R7 | **全部通过** |
| Worker MCP 实现与夹具对齐 | **完成** |
| 干净交付 | **是**，探针 MCP 与临时 automation 已撤除 |

## 任务 1 · 阶段 0 探针

报告：[probe/qoder/probe-report-qoder.md](probe/qoder/probe-report-qoder.md)

| 编号 | 结果 | 核心证据 |
|---|---|---|
| E0 | ✅ | Qoder Desktop 0.5.21；stdio MCP，`protocolVersion=2024-11-05` |
| E1 | ✅ | Qoder 本地 automation，60s 间隔，独立会话，真实触发多轮 |
| E2 | ✅ | 8 个 Worker 工具均由 Qoder GUI 会话实际调用；见 [gui-tool-sweep.md](probe/qoder/evidence/gui-tool-sweep.md) |
| E3 | ✅ | 第二轮 claim generation=2，携带上一轮 checkpoint 和已回答 decision，随后提交 |
| E4 | ✅ | 租约有效期间重复 automation 触发返回 `BUSY`，无双执行写文件 |
| E5 | ✅ | 所有写入位于分配 attempt 目录；路径与哈希已复核 |
| E6 | ✅ | 探针前 Credits used=71，完成后 used=155，客户端出现 +84 的真实用量；增量也包含当前协作会话，不能全部归因 automation |

阶段 0 关键失败与修复：

1. 项目 MCP 配置先放在父工作区，automation 子目录会话未加载 → 将同一配置放到 automation cwd 项目目录后成功。
2. 旧 Worker 进程 `request_decision` 返回 `INTERNAL_ERROR / UnicodeEncodeError` → Worker canonical JSON 与 stdio 输出改为 ASCII，增加 Unicode 回归测试。
3. 旧 stdio 进程不随代码更新 → 终止进程后由宿主重建；这验证了“配置/实现变更需要新会话或重连”。

探针 Group：

- `group-49fda26febe6` / `run-qoder-4f4e33d24a58`：SUCCEEDED，manifest `ed8496f34c562d310d94c3842e7d2ecd5ef29c415e56fec5941133a96cfc7f66`
- `group-13f28391e537` / `run-qoder-acef40586491`：SUCCEEDED，manifest `99c8af65ea69eda197ea1952631f68297b3cc6f0825571bfe875fde4b488c795`

## 任务 2 · Worker 可靠性自测 R1–R7

报告：[probe/qoder/reliability-report.md](probe/qoder/reliability-report.md)

原始结果：[probe/qoder/reliability-evidence.json](probe/qoder/reliability-evidence.json)

| 编号 | 结果 | 实际值 |
|---|---|---|
| R1 | ✅ | A RUNNING，B BUSY，单一 lease generation=1 |
| R2 | ✅ | 同 claim_request_id 恢复同一 generation 和 token |
| R3 | ✅ | 旧 generation → `FENCE_REJECTED` |
| R4 | ✅ | 过期后 claim → `RECONCILING`，写 `LEASE_EXPIRED` seq=221 |
| R5 | ✅ | 取消后 submit → `CANCELLED_REJECTED`，未覆盖终态 |
| R6 | ✅ | 同幂等键返回原 decision_id / manifest_hash，记录均只建 1 条 |
| R7 | ✅ | 连续 10 次写入 errors=0，expires_at 延长 100 分钟 |

自测直接连接 `C:\Users\JJ\.orchestration\state.db`，未使用内存库。

## 任务 3 · 夹具与实现对齐

### Worker MCP 代码

- `src/worker_mcp/core.py`
- `src/worker_mcp/server.py`
- `src/__init__.py`
- `src/worker_mcp/__init__.py`
- `run_worker_server.py`
- `test/test_worker_core.py`
- `test/test_worker_server.py`

实现：

- 8 个 Worker 工具：`claim_or_resume`、`renew_lease`、`checkpoint`、`yield`、`report_event`、`request_decision`、`publish_artifact`、`submit_result`
- `schema_version` 校验与 `DB_NOT_INITIALIZED` / `SCHEMA_INCOMPATIBLE`
- `server_secret` 只读 `schema_meta.server_secret`
- 租约、generation、owner token、幂等和隐式续租
- 过期租约自动 `RECONCILING`
- 产物路径边界和实际 sha256 复核
- 终态、取消和 fencing 错误码映射
- 支持可选的 target `run_id`，避免误领旧队列任务

### 夹具与文档

- `schema.provisional.sql`：对齐编排端 `db.py` MIGRATIONS v1
- `config.example.json`：Qoder Worker MCP 启动配置
- `automation-prompt.md`：Qoder 专用 automation 提示词与挂载说明
- `QODER-WORKER-README.md`：目录、启动、工具、测试和边界说明

## 验证证据

```powershell
cd C:\Users\JJ\Documents\Qoder\2026-11-28\3135cd77\orchestration-mcp
$env:PYTHONPATH = '.'
python -m unittest discover -s tests -v
python -m unittest discover -s test -t . -v
python tools/qoder_reliability_selftest.py
PYTHONPYCACHEPREFIX="$env:TEMP\qoder-pyc-check" python -m py_compile ...
```

结果：

- 编排端回归：**29/29 OK**
- Worker 单元/协议测试：**22/22 OK**
- Reliability：**R1–R7 全部 passed**
- 全部 Python 文件编译：**通过**
- 编译使用独立 `PYTHONPYCACHEPREFIX`，避免运行中的 MCP 进程锁定 `.pyc`

## 清理

- automation `b326de72-e68b-47dc-beb4-31610579f485` 已删除
- 项目 MCP `qoder-worker-probe` 已删除
- `orchestration-mcp/.mcp.json` 临时文件已删除
- 父工作区 `.mcp.json` 当前为 `{"mcpServers": {}}`
- 证据和 attempt 文件保留

## 遗留问题

1. E6 无法把 Credits 增量完全归因到 probe automation；需要下一阶段使用独立账号或独立计费窗口做严格归属。
2. 旧会话不会自动加载新 MCP 实现，Worker 升级后必须新会话/重连。
3. 当前只做协议层和 Worker MCP；产物完整性、失败上报、取消确认等阶段 5 项未做。
4. 当前目录不是 Git 仓库，未执行 commit；也未擅自初始化仓库。