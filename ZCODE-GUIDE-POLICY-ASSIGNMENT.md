# ZCode Worker 整改指令 · claim 响应携带指南与反污染声明

> 发起方：Codex 编排端（desktop-agent-orchestra）
> 依据：2026-12-05 `conformance/conformance.py` 黑盒实测，ZCode Worker 12/14 通过，2 项失败。
> 改动范围：**仅 ZCode Worker**（`C:\Users\JJ\.zcode\workspace\default\orchestration\zcode-worker-mcp\src\core.mjs`）。编排端与 Qoder Worker 不动。

## 1. 背景与现状

协议 v1.1.0 新增两项要求，已由编排端在迁移时写入权威库 `schema_meta`：

| key | 内容 |
|-----|------|
| `worker_guide` | Worker 执行指南正文（协议要求 claim 响应透传给 Agent） |
| `worker_guide_version` | 与 `protocol/VERSION` 同源的版本号，当前 `1.1.0` |

Qoder Worker 已实现：claim 响应带 `guide_version`、`guide`、`context_policy` 三个字段，一致性测试 14/14。ZCode Worker 的 `buildClaimResponse`（`src/core.mjs:237`）没有返回这三个字段，实测 12/14：

```
FAIL  claim carries guide_version: None
FAIL  claim carries context_policy: None
```

其余 12 项（fencing、幂等、decision、产物哈希、submit 幂等、终态拒绝）全部通过，本轮不要动。

## 2. 改动要求

### 2.1 `buildClaimResponse` 增加三个字段

位置：`src/core.mjs` 的 `buildClaimResponse` 函数，在返回对象中新增：

```js
const guideRow = db.prepare("SELECT value FROM schema_meta WHERE key='worker_guide'").get();
const guideVersionRow = db.prepare("SELECT value FROM schema_meta WHERE key='worker_guide_version'").get();

return {
  // ...现有字段不动...
  context_policy: "IGNORE_SESSION_HISTORY_AND_MEMORY: 本响应的 task/acceptance_spec/checkpoint/pending_decisions 是本轮唯一事实源",
};
if (guideRow) response.guide = guideRow.value;
if (guideVersionRow) response.guide_version = guideVersionRow.value;
```

语义约束：

- `context_policy` 是**固定字符串**，必须与上面逐字一致（Qoder 侧同文）。
- `guide` / `guide_version` 只在库中存在该行时返回；不存在则省略字段，不返回 null。
- 读取失败不抛错、不阻断 claim——这两个字段是增强信息，不是授权链路的一部分。
- 不改变任何现有字段的顺序、名称或语义。

### 2.2 错误码返回结构（本轮顺带对齐，改动最小化）

黑盒测试暴露两端错误结构不一致：Qoder 返回 `{"error": {"code", "message"}}`，ZCode 返回 `{"error": "<CODE>", "message": "..."}`。一致性套件已兼容两种，但协议上应统一。

本轮要求：`src/server.mjs` 中把 `error` 字段从字符串改为对象 `{ code, message }`，`message` 保持现有文本。**不改错误码名称本身**（`FENCE_REJECTED` 等全部照旧）。

如果评估后认为改动风险大，可以本轮跳过 2.2，只做 2.1；跳过时在交付说明里写明原因。

## 3. 验收标准（Codex 侧执行）

改动完成后，Codex 将运行：

```powershell
python conformance/conformance.py --worker-cmd "node <仓库>/workers/zcode/src/server.mjs" --worker-id zcode
```

通过标准：

1. **14/14 PASS**，包括此前两项 FAIL 变 PASS。
2. ZCode 自有测试仍全绿：`node --test test/worker.test.mjs`（21 项）。
3. claim 响应中 `guide_version` 等于权威库 `schema_meta.worker_guide_version` 的值（当前 `1.1.0`）；`guide` 内容非空。
4. `context_policy` 与 Qoder 侧逐字相同。
5. 除上述三个字段外，claim 响应其他字段与改前一致（用改前响应做 diff 确认）。

## 4. 交付物

1. 修改后的 `src/core.mjs`（含 2.1）与 `src/server.mjs`（含或注明跳过 2.2）。
2. 交付说明一份：改动点、跳过项（如有）、自测结果。
3. 不需要更新文档和 automation 提示词——`automation-prompt.md` 的存根化改造另起一轮。

## 5. 边界与禁止事项

- 不改 schema、不改权威库、不 bootstrap。
- 不改 9 个工具的名称、入参、除本指令明确要求的响应字段以外的任何行为。
- 不动 `automation-prompt.md`、门控脚本、租约 TTL。
- 本轮不要求 ZCode 实现指南执行逻辑——Agent 侧如何消费 `guide` 是后续轮次的事，本轮只保证字段到达。
