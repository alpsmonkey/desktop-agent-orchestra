# Codex 交接报告：orchestration-mcp 核心协议首轮修复

日期：2026-11-28

项目目录：`C:\Users\JJ\Documents\Qoder\2026-11-28\3135cd77\orchestration-mcp`

## 已完成

1. **所有权校验修复**
   - `_verify_lease()` 现在同时校验 generation、服务端派生 token 哈希和调用方传入的 `owner_token`。
   - 错误 token 返回 `FENCE_REJECTED`。

2. **待决策领取修复**
   - 当前 attempt 存在 `PENDING` 决策时，`yield_lease()` 保持 `WAITING_CODEX`。
   - `claim_or_resume()` 在决策未全部回答时返回 `NO_TASK`。
   - 所有决策回答后才恢复 `READY`。
   - 领取响应重新读取状态，避免返回过期状态。

3. **决策异常路径修复**
   - `request_decision()` 的非法 `kind` 返回 `ProtocolError("INVALID_KIND")`。
   - 异常路径改为调用 `self.conn.rollback()`，不再触发 `AttributeError`。
   - 失败事务不会遗留决策记录或错误状态。

## 修改文件

- `orchestration_mcp/core.py`
- `tests/test_core.py`
- `README_CN.md`

## 验证结果

执行命令：

```bash
PYTHONPATH=. python -m unittest discover -s tests -v
python -m py_compile orchestration_mcp/__init__.py orchestration_mcp/core.py orchestration_mcp/db.py tests/test_core.py
```

结果：

- 完整回归测试：**11/11 通过**
- Python 编译检查：**通过**

新增回归覆盖：

- 错误 owner token 拒绝
- 待决策禁止再次领取
- 非法决策类型回滚并返回协议错误

## 尚未完成

以下项目应在接入生产 MCP Server 前完成：

- [ ] 过期租约自动进入 `RECONCILING`
- [ ] 增加 `renew_lease`
- [ ] 增加 Worker 失败上报
- [ ] 增加取消确认
- [ ] 增加 coordinator tick 完成与租约释放
- [ ] 收紧 `reconcile_run` 状态约束，禁止重开终态
- [ ] 新 attempt 使用独立 worktree 和 artifact 目录
- [ ] 新 attempt 重置 verification 状态
- [ ] Worker 幂等键按 Worker/run 隔离
- [ ] 提交时独立计算并复核候选文件哈希
- [ ] `publish_artifact` 复核文件实际哈希
- [ ] `submit_verification` 校验当前 attempt、`SUBMITTED` 状态、合法 verdict 和 manifest 未变化
- [ ] 增加真实并发、崩溃恢复、取消竞争和过期租约测试
- [ ] 实现 MCP Server 入口与工具注册

## 当前结论

核心协议已修复首批 3 个已复现的 P0 缺陷，但当前实现仍不能直接用于生产编排。下一步应先补齐租约生命周期、恢复语义、产物完整性和验证约束，再接入 MCP Server。
