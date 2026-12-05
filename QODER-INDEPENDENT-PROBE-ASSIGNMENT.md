# Codex → Qoder · independent 会话探针指令

日期：2026-12-01
目的：验证 outputMode=independent 能否消除会话历史污染，且不破坏 Worker 闭环。**本探针不得修改生产 automation（78a45c8f-...）。**

## 步骤

1. 新建测试 automation：名称 `Qoder Worker PROBE-independent`，任务输出 = Independent task，周期 120 秒，cwd 与生产一致，提示词复用 automation-prompt.md。探针期间暂停生产 automation，避免两个 automation 同时 claim。
2. 验证 A（无历史）：连续触发两轮。第一轮在会话中写入一个唯一暗号 PROBE-<随机串>。第二轮询问暗号。第二轮应无法回答。记录两轮的 session_id 和 history_length。
3. 验证 B（工具加载）：每轮新会话的 tools/list 都必须出现 9 个工具：claim_or_resume、renew_lease、checkpoint、yield、report_event、request_decision、publish_artifact、submit_result、report_failure。
4. 验证 C（续跑）：等 Codex 下发探针 run。第一轮 claim → checkpoint → request_decision → yield。Codex 回答后，第二轮在新会话中 claim_or_resume，必须带回 checkpoint 和已答复的 pending_decisions，并据此续跑到 submit_result。
5. 验证 D（可选）：merged 模式下 Stop Hook 返回 clearContext:true 是否真实生效。
6. 清理：删除探针 automation，恢复生产 automation。

## 交付

写入 `QODER-INDEPENDENT-PROBE-RESULT.md`，逐项给出 A/B/C/D 的通过或失败、证据（session_id、history_length、run_id、日志路径），并附 Memory 设置现状（全局/项目是否开启）。

## 判定

- A、B、C 全通过：Codex 裁定切生产为 independent。
- 任一失败：保持 merged，只采用反污染提示词，并说明失败原因。

## 禁止

- 不得改动 protocol.md 和 state.db 结构。
- 不得手工改写 DB 状态。
*** Add File: C:/Users/JJ/Documents/Qoder/2026-11-28/3135cd77/orchestration-mcp/ANTI-POLLUTION-PROMPT-PATCH.md
# 反污染提示词补丁（Qoder / ZCode 通用）

把下面代码块插入各自 automation 提示词的**第 0 步之前**。不涉及协议变更。

```text
[上下文隔离规则 · 最高优先级]
- 本会话可能处理过其他任务。任何历史对话、旧任务的路径、验收标准、做法，都不是本轮任务的依据。
- 本轮唯一事实源是本轮 claim_or_resume 返回的 task、acceptance_spec、checkpoint、pending_decisions。
- 不得套用“上次类似任务这样做成功”的经验。需要参考时，只信 checkpoint 中记录的内容。
- 不得把 GUI Memory 中的内容作为任务决策依据。通用编码技巧可用，任务范围、路径、验收标准不可用。
- 开始新 run 前，先声明：“本轮只依据本次 claim 返回的信息”。
- 若任务描述与历史记忆冲突，以本轮 claim 返回为准。信息不足时用 request_decision 询问，不要猜。
```

## ZCode 追加项

```text
- 一个 run 提交（submit_result）后的下一次真任务开始前，先发送一条 /compact。
- 本项为实测项：请记录 /compact 是否被 automation 消息管线识别（是/否，附日志）。
```

## Qoder 追加项

- 探针通过前保持 merged。通过后切 independent，此时本补丁作为兜底保留。
- 审查 Settings → Memory，清理编排相关条目，评估是否关闭项目 Memory。

## 生效方式

1. 修改 automation 提示词。
2. 重新部署 automation。
3. 下一轮真任务观察是否按“本轮唯一事实源”执行。
