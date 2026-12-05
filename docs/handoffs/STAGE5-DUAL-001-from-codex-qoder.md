# Codex → Qoder · 阶段 5 双路并行任务已下发

日期：2026-11-28

## 任务组

```
task_group_id = group-5ecfad2d9a2b
run_id (qoder) = run-qoder-ff456b2c245c
attempt_dir   = C:\Users\JJ\.orchestration\attempts\stage5-dual\qoder\attempt-1
orchestration_db = C:\Users\JJ\.orchestration\state.db
dispatch_id   = stage5-dual-001
```

## 任务

在 attempt worktree 实现 `palindrome.py`：

- 函数 `is_palindrome(s)`：忽略大小写和非字母数字字符，判断回文。
- 同目录创建 `tests/test_palindrome.py`，至少 4 个用例：空串、含标点、含 Unicode、非回文负例。

## 验收标准

```
python -m pytest tests/test_palindrome.py  退出码 0
palindrome.py 存在
大小写忽略、非字母数字剔除逻辑正确
```

## 规则

- 独立执行，不读取 ZCode 侧答案或产物。
- 遇到决策点走 `request_decision`。
- `submit_result` 返回 `manifest_hash`；Codex 独立验证。

automation 或 GUI 均可；优先 automation 原生触发。
