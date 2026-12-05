// ZCode Worker MCP · stdio 入口(协议 v1.0.0)
// 用法:node src/server.mjs [--db <path>]
// 未经 ORCHESTRATION_DB 或 --db 指定时,使用契约默认路径 %USERPROFILE%\.orchestration\state.db
import * as readline from 'node:readline';
import * as path from 'node:path';
import * as os from 'node:os';
import { openDb, createWorkerCore, WORKER_ID, PROTOCOL_VERSION } from './core.mjs';

const argDb = (() => {
  const i = process.argv.indexOf('--db');
  return i !== -1 ? process.argv[i + 1] : process.env.ORCHESTRATION_DB;
})();
const dbPath = argDb ?? path.join(os.homedir(), '.orchestration', 'state.db');
const bootstrap = process.env.ORCHESTRATION_BOOTSTRAP === '1'; // 仅开发夹具使用;生产由编排端迁移

const db = openDb(dbPath, { bootstrap });
const core = createWorkerCore(db);

const TOOLS = [
  { name: 'claim_or_resume', description: '原子领取或续跑;返回租约、检查点、已答复决策', inputSchema: { type: 'object', properties: { claim_request_id: { type: 'string' }, worker_instance_id: { type: 'string' } }, required: ['claim_request_id'] } },
  { name: 'checkpoint', description: '保存可恢复检查点', inputSchema: { type: 'object', properties: { run_id: { type: 'string' }, attempt_no: { type: 'integer' }, generation: { type: 'integer' }, owner_token: { type: 'string' }, idempotency_key: { type: 'string' }, checkpoint_json: { type: 'object' } }, required: ['run_id', 'attempt_no', 'generation', 'owner_token', 'idempotency_key'] } },
  { name: 'yield', description: '在安全点释放租约,结束当前 automation 回合', inputSchema: { type: 'object', properties: { run_id: { type: 'string' }, attempt_no: { type: 'integer' }, generation: { type: 'integer' }, owner_token: { type: 'string' }, idempotency_key: { type: 'string' } }, required: ['run_id', 'attempt_no', 'generation', 'owner_token', 'idempotency_key'] } },
  { name: 'report_event', description: '上报进度和事件', inputSchema: { type: 'object', properties: { run_id: { type: 'string' }, attempt_no: { type: 'integer' }, generation: { type: 'integer' }, owner_token: { type: 'string' }, idempotency_key: { type: 'string' }, type: { type: 'string' }, payload: { type: 'object' } }, required: ['run_id', 'attempt_no', 'generation', 'owner_token', 'idempotency_key'] } },
  { name: 'request_decision', description: '非阻塞提交问题或审批,立即返回 decision_id', inputSchema: { type: 'object', properties: { run_id: { type: 'string' }, attempt_no: { type: 'integer' }, generation: { type: 'integer' }, owner_token: { type: 'string' }, idempotency_key: { type: 'string' }, kind: { type: 'string', enum: ['QUESTION', 'APPROVAL'] }, question: { type: 'string' }, context: { type: 'object' }, action: { type: 'object' }, input_hash: { type: 'string' } }, required: ['run_id', 'attempt_no', 'generation', 'owner_token', 'idempotency_key', 'question'] } },
  { name: 'publish_artifact', description: '校验 attempt 路径并登记产物哈希', inputSchema: { type: 'object', properties: { run_id: { type: 'string' }, attempt_no: { type: 'integer' }, generation: { type: 'integer' }, owner_token: { type: 'string' }, idempotency_key: { type: 'string' }, name: { type: 'string' }, path: { type: 'string' }, sha256: { type: 'string' } }, required: ['run_id', 'attempt_no', 'generation', 'owner_token', 'idempotency_key', 'name', 'path'] } },
  { name: 'submit_result', description: '冻结候选结果,状态变为 SUBMITTED', inputSchema: { type: 'object', properties: { run_id: { type: 'string' }, attempt_no: { type: 'integer' }, generation: { type: 'integer' }, owner_token: { type: 'string' }, idempotency_key: { type: 'string' }, changed_files: { type: 'array' }, untracked_files: { type: 'array' }, worker_tests: { type: 'array' }, artifacts: { type: 'array' } }, required: ['run_id', 'attempt_no', 'generation', 'owner_token', 'idempotency_key'] } },
  { name: 'renew_lease', description: '延长当前有效租约(单次上限 lease_ttl_ms)', inputSchema: { type: 'object', properties: { run_id: { type: 'string' }, attempt_no: { type: 'integer' }, generation: { type: 'integer' }, owner_token: { type: 'string' }, idempotency_key: { type: 'string' }, extend_ms: { type: 'integer' } }, required: ['run_id', 'attempt_no', 'generation', 'owner_token', 'idempotency_key'] } },
  { name: 'report_failure', description: '上报执行失败:run 进入 RECONCILING,等待 Codex 裁定', inputSchema: { type: 'object', properties: { run_id: { type: 'string' }, attempt_no: { type: 'integer' }, generation: { type: 'integer' }, owner_token: { type: 'string' }, idempotency_key: { type: 'string' }, reason: { type: 'string' }, error_code: { type: 'string' }, details: { type: 'object' } }, required: ['run_id', 'attempt_no', 'generation', 'owner_token', 'idempotency_key', 'reason'] } },
];

const text = (value) => ({ content: [{ type: 'text', text: typeof value === 'string' ? value : JSON.stringify(value) }] });

function dispatchTool(name, args) {
  switch (name) {
    case 'claim_or_resume': return core.claimOrResume({ claim_request_id: args.claim_request_id, worker_instance_id: args.worker_instance_id });
    case 'checkpoint': return core.checkpoint(args);
    case 'yield': return core.yieldLease(args);
    case 'report_event': return core.reportEvent(args);
    case 'request_decision': return core.requestDecision(args);
    case 'publish_artifact': return core.publishArtifact(args);
    case 'submit_result': return core.submitResult(args);
    case 'renew_lease': return core.renewLeaseTool(args);
    case 'report_failure': return core.reportFailure(args);
    default: throw new Error(`unknown tool: ${name}`);
  }
}

const reply = (msg, result) => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id: msg.id, result }) + '\n');
const replyError = (msg, code, message) => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id: msg.id, error: { code: -32000, data: { code, message }, message } }) + '\n');

const rl = readline.createInterface({ input: process.stdin, terminal: false });
rl.on('line', (line) => {
  if (!line.trim()) return;
  let msg;
  try { msg = JSON.parse(line); } catch { return; }
  try {
    if (msg.method === 'initialize') {
      reply(msg, { protocolVersion: msg.params?.protocolVersion ?? '2025-06-18', capabilities: { tools: {} }, serverInfo: { name: `zcode-worker-mcp`, version: PROTOCOL_VERSION }, worker_id: WORKER_ID, protocol_version: PROTOCOL_VERSION });
    } else if (msg.method === 'tools/list') {
      reply(msg, { tools: TOOLS });
    } else if (msg.method === 'tools/call') {
      try { reply(msg, text(dispatchTool(msg.params.name, msg.params.arguments ?? {}))); }
      catch (err) {
        const code = err.code ?? 'INTERNAL';
        if (code === 'INTERNAL') console.error(err);
        // R3 2.2:错误结构统一为 {error: {code, message}}(与 Qoder 对齐)
        reply(msg, { content: [{ type: 'text', text: JSON.stringify({ error: { code, message: err.message } }) }], isError: true });
      }
    } else if (msg.method === 'ping') {
      reply(msg, {});
    }
  } catch (err) {
    if (msg.id !== undefined && msg.id !== null) replyError(msg, 'INTERNAL', err.message);
  }
});
rl.on('close', () => process.exit(0));
