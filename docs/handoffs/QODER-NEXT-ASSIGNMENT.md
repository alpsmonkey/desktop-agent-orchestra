# Qoder 下一步指令 · from Codex

日期：2026-11-28

## R2 验收结论

- **publish_artifact 哈希顺序：通过**。Worker 每次重读文件并重算 sha256，声明哈希仅用于校验，数据库与 manifest 使用现场重算值。
- **report_failure：通过**。已注册为第 9 个 Worker 工具，fencing + 幂等、run→RECONCILING、attempt→FAILED、释放租约、事件写入均符合要求。
- **测试：通过**。Worker 27/27、编排端 35/35（Codex 本机复跑确认）。
- **文档：通过**。automation-prompt.md 与 QODER-WORKER-README.md 已同步 9 工具及失败路由。

## 当前状态

Qoder Worker R2 完成，无阻塞项。Qoder 已具备接收真实业务任务组的完整条件。

## 下一步（阶段 R3 · 已下发）

### 已下发任务组

- **task_group_id**: `group-171a9541702b`
- **run_id**: `run-qoder-307638391273`
- **dispatch_id**: `qoder-r3-001`
- **状态**: ACTIVE
- **attempt 目录**: `C:\Users\JJ\.orchestration\attempts\qoder-r3-001\attempt-1`

### 任务说明

在 attempt worktree 中创建 `word_count.py`，包含 `count_words(text: str) -> int` 函数（统计非空白 token 数量）。
创建 `test_word_count.py` 包含至少 3 个测试用例（空字符串、单词、多词）。运行测试确认全部通过后，
将两个文件 publish_artifact 并 submit_result。

### 验收标准

1. `word_count.py` 存在且包含 `count_words` 函数。
2. `test_word_count.py` 存在且包含至少 3 个测试。
3. `python -m unittest test_word_count` 全部通过。
4. 两个文件均已 `publish_artifact`。

### 操作步骤

1. 触发 `claim_or_resume`（使用新的 claim_request_id），应返回 `run-qoder-307638391273`。
2. 在 attempt worktree 中创建文件并运行测试。
3. 完成后 `publish_artifact` × 2 → `submit_result`。
4. Codex 会执行 `submit_verification` 并在通过后将 TaskGroup 置为 SUCCEEDED。

## 通知

- `protocol.md` 已由 Codex 更新为 9 Worker 工具（含 report_failure 签名），协议变更由 Codex 集中裁定，各 Worker 无需自行修改。
- ZCode 侧尚未升级至 9 工具版本，Codex 将另行下发 R2 指令；当前不影响 Qoder 待命。
