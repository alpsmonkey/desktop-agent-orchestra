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
