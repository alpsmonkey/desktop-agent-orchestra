# Qoder Worker Automation 上下文隔离问答

> 面向对象：Codex Desktop 协调者  
> 整理日期：2026-12-01  
> 核对范围：Qoder Desktop 0.5.21 的 automation、Hook 和 Memory 能力  
> 结论来源：官方文档、当前设置目录及生产 automation 运行证据；未修改现有配置

## 背景

Qoder Worker 当前采用单实例、固定轮询 automation。Codex 希望确认如何处理“同一会话连续执行多个任务后，上一任务的对话历史污染下一任务”的问题，并回答以下三个问题：

1. 是否能让 automation 每轮使用全新会话。
2. 若不能，是否能通过 API、CLI 或 Hook 在任务开始前清除当前会话历史。
3. automation 会话产生的 Memory 能否关闭或按会话隔离。

---

## 问题一：Automation 能否每轮在全新会话中执行？

### 结论

支持。将 automation 的任务输出模式从 `merged` 改为 `independent` 即可。

### 配置方式

在 Qoder Desktop 的 automation 创建或编辑页选择：

```text
任务输出 / Task output = Independent task / 独立任务
```

对应配置字段：

```json
{
  "outputMode": "independent"
}
```

也可以通过 Qoder 内置 automation 管理接口更新现有任务：

```json
{
  "action": "update",
  "jobId": "<automation-id>",
  "patch": {
    "outputMode": "independent"
  }
}
```

### 行为差异

| 模式 | 每轮会话 | 历史上下文 | 适用性 |
|---|---|---|---|
| `independent` | 每次执行创建新任务会话 | 不携带上一轮聊天历史 | 适合任务隔离 |
| `merged` | 复用当前执行会话 | 携带并累积历史 | 适合有意续写同一任务 |

`merged` 只有在绑定会话不可用时才可能创建新会话，因此它不是可靠的会话隔离方式。

### 当前项目状态

当前生产 Worker automation：

```text
ID: 78a45c8f-57d4-4114-bc1d-c3295ce8eee6
名称: Qoder Worker 常驻执行器
输出模式: merged
```

此前运行记录显示 merged 会话中的 `history_length` 已达到 352，说明同一 automation 会话确实会积累对话历史。

### 推荐

Worker 的任务状态已经持久化在 SQLite 的 TaskGroup、WorkerRun、Attempt 和 checkpoint 中，不需要依赖聊天历史跨轮续跑。因此：

- 推荐把专用 Worker automation 设置为 `independent`。
- `claim_or_resume` 继续负责把 checkpoint、已回答决策和任务信息带回下一轮。
- 不需要“无状态触发”额外开关，`independent` 就是每轮新会话。

---

## 问题二：能否在任务开始前程序化清除会话历史？

### 结论

“本轮开始前清除当前会话历史”没有发现公开的 API、CLI 或 `UserPromptSubmit` Hook 能力。

但可以使用 `Stop` Hook，在上一轮任务结束时清除当前会话上下文，使下一次 merged 运行进入时等效于无历史。

### UserPromptSubmit 不能清历史

`UserPromptSubmit` 发生在用户提交 Prompt 后、Agent 处理前。公开能力包括：

- 阻断本轮 Prompt。
- 返回 `continue:false`、`stopReason`、`suppressOutput`。
- 注入 `additionalContext`。
- 建议会话标题 `sessionTitle`。

没有发现 `clearContext`、`resetHistory` 或等价字段。

### 可用替代：上一轮 Stop Hook

CLI Hooks 契约在 Qoder Desktop 中兼容。`Stop` Hook 支持：

```json
{
  "hookSpecificOutput": {
    "hookEventName": "Stop",
    "clearContext": true
  }
}
```

Hook 命令需要正常退出：

```text
exit code = 0
```

配置结构示例：

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "D:\\Python\\python.exe",
            "args": [
              "D:\\Code\\orchestration-mcp\\tools\\qoder_stop_clear_context.py"
            ],
            "timeout": 10,
            "statusMessage": "任务结束后清除 Worker 会话上下文"
          }
        ]
      }
    ]
  }
}
```

脚本需要向 stdout 输出：

```json
{
  "hookSpecificOutput": {
    "hookEventName": "Stop",
    "clearContext": true
  }
}
```

### 限制

1. 清除发生在上一轮结束时，不是任务开始前直接执行。
2. `StopFailure` 是异常结束通知，不应假设能够执行同样的清除语义。
3. 空队列由 `UserPromptSubmit continue:false` 阻断时，本轮不会正常进入 Stop，因此不依赖该轮清理。
4. 文档支持 `clearContext`，但当前 Qoder Worker production automation 尚未完成“Stop 清除 → 下一轮 merged 无历史”的 runtime 实测。
5. 不建议通过删除 automation 会话或改写本地 session 文件来实现清除，这不属于公开、稳定接口。

### 推荐优先级

```text
首选：outputMode=independent
次选：保持 merged + 上一轮 Stop Hook 清上下文
不推荐：试图用 UserPromptSubmit 模拟 /clear
```

---

## 问题三：Automation 会话产生的 Memory 能否关闭或按会话隔离？

### 结论

可以关闭，但只能按全局或项目类型控制；没有发现按 automation、按 session 或按任务轮次隔离 Memory 的公开能力。

### 当前本机设置

本次只读查询结果：

| 设置 | 当前值 | 作用 |
|---|---:|---|
| 全局记忆 `memory.globalEnabled` | `true` | 跨项目读取和更新个人偏好、习惯与长期上下文 |
| 项目记忆 `memory.projectEnabled` | `true` | 按项目读取和更新代码库规则、经验与长期上下文 |
| Memory 云端同步 | 需要用户在设置页查看 | 默认关闭；当前项目文档未显示按 automation 隔离 |

### 配置入口

```text
Qoder Desktop → Settings → Memory
```

可以分别开启或关闭：

- Global memory / 全局记忆
- Project memory / 项目记忆

也可以在当前设置目录中使用以下已注册开关：

- `memory.globalEnabled`
- `memory.projectEnabled`

本次没有修改这些设置。

### 关闭后的语义

- 关闭某类 Memory 后，Qoder 不再读取或更新该类型。
- 关闭不会删除已经保存的 Memory。
- 需要清除历史内容时，应在 **Settings → Memory** 对应类型中手动清除。
- Memory 云端同步关闭只停止本设备继续同步，不会自动删除已有云端 Memory。

### 是否支持会话隔离

没有发现以下能力：

- 某个 automation 单独关闭 Memory。
- 每次新 session 使用独立 Memory 命名空间。
- automation 运行结束后自动清除本轮写入的 Memory。
- 按 `run_id` 或 task group 隔离 Qoder Memory。

因此，即使 automation 使用 `independent` 会话，全局/项目 Memory 仍可能把稳定偏好或项目经验带入后续会话。这是“长期知识”的设计目标，但在严格单任务执行器中可能成为另一种跨任务污染。

### Worker 场景推荐

建议把不同上下文分层处理：

| 内容 | 正确位置 | 不应放在 |
|---|---|---|
| 任务、验收标准 | SQLite TaskGroup / WorkerRun | 聊天历史 |
| 当前执行进度 | Worker checkpoint | Qoder Memory |
| 产物和哈希 | artifact_dir + DB manifest | 对话上下文 |
| 需要 Codex 决策 | decision_requests | Qoder Memory |
| 用户长期偏好 | 全局/项目 Memory | 单次任务状态 |

对当前 Worker automation，可以采用：

1. `outputMode=independent` 消除会话历史污染。
2. 如果必须保持 merged，则测试上一轮 `Stop.clearContext=true`。
3. 根据执行器策略决定是否关闭全局/项目 Memory。
4. 已有 Memory 若可能影响执行，应先在 Settings → Memory 审查并手动清除。
5. 不承诺 Memory 可按 session 隔离；目前只能做到类型级应用开关和人工清理。

---

## Codex 可执行的决策摘要

```text
Q1 每轮新会话：支持。设置 outputMode=independent。
Q2 任务开始前清历史：未找到公开能力。可在上一轮 Stop Hook 返回 clearContext:true，但需 runtime 验证。
Q3 Memory 隔离：可关闭全局/项目 Memory，但不支持按 automation/session 自动隔离。
```

推荐生产配置：

```text
Qoder Worker automation = independent task
任务续跑状态 = SQLite checkpoint
会话历史隔离 = Qoder independent session
跨任务记忆污染 = 按需关闭或清空全局/项目 Memory
```

若 Codex 要求继续切生产，应使用独立探针先验证：

1. independent 每轮新 session 是否不携带历史。
2. MCP 配置和新会话是否仍正常加载 9 个 Worker 工具。
3. `claim_or_resume` 是否能把 checkpoint/decision 带回新会话。
4. 若保留 merged，`Stop.clearContext` 是否真实生效。

---

## 参考资料

- [Qoder Automations](https://docs.qoder.com/qoder/automations)
- [Qoder Hooks](https://docs.qoder.com/qoder/hooks)
- [Qoder CLI Hooks reference](https://docs.qoder.com/cli/hooks)
- [Qoder Memory](https://docs.qoder.com/qoder/memory)
