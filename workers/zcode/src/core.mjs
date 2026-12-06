// ZCode Worker MCP · 数据核心层 —— 已对齐 Codex 权威 schema(2026-11-28 实测 introspection)
import { DatabaseSync } from 'node:sqlite';
import * as crypto from 'node:crypto';
import * as fs from 'node:fs';
import * as path from 'node:path';

export const WORKER_ID = 'zcode';
export const PROTOCOL_VERSION = fs.readFileSync(new URL('../../../protocol/VERSION', import.meta.url), 'utf8').trim();
export const SCHEMA_VERSION = '1';

export class ProtocolError extends Error {
  constructor(code, message) { super(`${code}: ${message}`); this.code = code; }
}

const now = () => new Date().toISOString();
const sha256 = (s) => crypto.createHash('sha256').update(s).digest('hex');

// 稳定序列化(键排序)—— 幂等键内容比较与 manifest 哈希的基础
export function canonical(value) {
  if (value === null || typeof value !== 'object') return JSON.stringify(value ?? null);
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
  const keys = Object.keys(value).sort();
  return '{' + keys.map((k) => JSON.stringify(k) + ':' + canonical(value[k])).join(',') + '}';
}

const fileSha256 = (p) => sha256(fs.readFileSync(p));

function artifactOnDisk(candidate, root, declaredHash) {
  if (typeof candidate !== 'string' || !candidate) {
    throw new ProtocolError('ARTIFACT_PATH_REQUIRED', '产物路径不能为空');
  }
  const base = fs.realpathSync.native(root);
  let resolved;
  try {
    resolved = fs.realpathSync.native(candidate);
  } catch (error) {
    if (error.code === 'ENOENT' || error.code === 'ENOTDIR') {
      throw new ProtocolError('ARTIFACT_MISSING', '产物文件不存在');
    }
    throw error;
  }
  const relative = path.relative(base, resolved);
  if (!relative || relative === '..' || relative.startsWith('..' + path.sep) || path.isAbsolute(relative)) {
    throw new ProtocolError('PATH_ESCAPE', '路径必须位于当前 attempt 目录内');
  }
  if (!fs.statSync(resolved).isFile()) throw new ProtocolError('ARTIFACT_MISSING', '产物必须是普通文件');
  const actualHash = fileSha256(resolved);
  if (declaredHash && declaredHash.toLowerCase() !== actualHash) {
    throw new ProtocolError('HASH_MISMATCH', '声明的 sha256 与文件实际哈希不一致');
  }
  return { path: resolved, sha256: actualHash };
}

// node:sqlite 无事务辅助:手动短事务(BEGIN IMMEDIATE 拿写锁,防多进程并发写)
export function tx(db, fn) {
  db.exec('BEGIN IMMEDIATE');
  try {
    const result = fn();
    db.exec('COMMIT');
    return result;
  } catch (err) {
    try { db.exec('ROLLBACK'); } catch { /* 已回滚 */ }
    throw err;
  }
}

export function openDb(dbPath, { bootstrap = false } = {}) {
  if (!bootstrap && !fs.existsSync(dbPath)) {
    throw new ProtocolError('DB_NOT_INITIALIZED', '权威数据库未初始化');
  }
  const db = new DatabaseSync(dbPath);
  try {
    db.exec('PRAGMA busy_timeout=5000');
    db.exec('PRAGMA foreign_keys=ON');
    if (bootstrap) {
      const ddl = fs.readFileSync(new URL('../../../protocol/schema.sql', import.meta.url), 'utf8');
      db.exec(ddl);
      db.prepare("INSERT OR IGNORE INTO schema_meta(key,value) VALUES('schema_version',?)").run(SCHEMA_VERSION);
      db.prepare("INSERT OR IGNORE INTO schema_meta(key,value) VALUES('protocol_version',?)").run(PROTOCOL_VERSION);
      db.prepare("INSERT OR IGNORE INTO schema_meta(key,value) VALUES('server_secret',?)")
        .run(crypto.randomBytes(32).toString('hex'));
    }
    const hasMeta = db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'").get();
    const schema = hasMeta && getMeta(db, 'schema_version');
    if (!schema) throw new ProtocolError('DB_NOT_INITIALIZED', '权威数据库未初始化');
    if (schema !== SCHEMA_VERSION) throw new ProtocolError('SCHEMA_INCOMPATIBLE', `schema_version ${schema} 与本 Worker 要求的 ${SCHEMA_VERSION} 不兼容`);
    const protocol = getMeta(db, 'protocol_version');
    if (protocol !== undefined && !['1.0.0', PROTOCOL_VERSION].includes(protocol)) {
      throw new ProtocolError('PROTOCOL_INCOMPATIBLE', `protocol_version ${protocol} 不受当前 Worker 支持`);
    }
    db.exec('PRAGMA journal_mode=WAL');
    return db;
  } catch (error) {
    db.close();
    throw error;
  }
}

const getMeta = (db, key) => db.prepare('SELECT value FROM schema_meta WHERE key=?').get(key)?.value;

let warnedTtl = false;
const leaseTtlMs = (db) => {
  const v = getMeta(db, 'lease_ttl_ms');
  if (v == null) {
    if (!warnedTtl) {
      console.error('[zcode-worker] schema_meta.lease_ttl_ms 缺失(应由编排端初始化写入),使用内置默认 600000 — FDB-03');
      warnedTtl = true;
    }
    return 600000;
  }
  return Number(v);
};

// FDB-05:优先 server_secrets(key,value);实测权威库当前密钥在 schema_meta.server_secret
function getServerSecret(db) {
  try {
    const row = db.prepare('SELECT value FROM server_secrets ORDER BY key LIMIT 1').get();
    if (row?.value) return String(row.value);
  } catch { /* 表缺失或列不匹配时回落 */ }
  return getMeta(db, 'server_secret');
}

function deriveToken(db, runId, attemptNo, claimRequestId) {
  return sha256(`${runId}:${attemptNo}:${claimRequestId}:${getServerSecret(db)}`);
}

// FDB-01(Codex 裁定口径):成功写入隐式续租 expires_at = max(current, now) + extend_ms
// extend_ms 缺省 = lease_ttl_ms;显式 renew_lease 可指定但单次上限亦为 lease_ttl_ms
function renewLease(db, lease, extendMs) {
  const extend = extendMs ?? leaseTtlMs(db);
  const base = Math.max(Number.isNaN(Date.parse(lease.expires_at)) ? 0 : Date.parse(lease.expires_at), Date.now());
  const next = new Date(base + extend).toISOString();
  db.prepare('UPDATE leases SET expires_at=?, last_progress_at=? WHERE run_id=? AND attempt_no=? AND released_at IS NULL')
    .run(next, now(), lease.run_id, lease.attempt_no);
  return next;
}

function appendEvent(db, run, attemptNo, generation, type, payload) {
  const r = db.prepare(
    'INSERT INTO events(task_group_id, run_id, attempt_no, generation, type, payload_json, created_at) VALUES(?,?,?,?,?,?,?)',
  ).run(run.task_group_id, run.run_id, attemptNo, generation, type, canonical(payload ?? {}), now());
  return Number(r.lastInsertid ?? r.lastInsertRowid);
}

function touchRun(db, runId) {
  db.prepare('UPDATE worker_runs SET updated_at=? WHERE run_id=?').run(now(), runId);
}

// ---- 幂等包装:同键同内容返回原结果;同键异内容 IDEMPOTENCY_CONFLICT ----
// 权威表无 request_hash 列 → 请求哈希包在 result_json 内
function withIdempotency(db, operation, idempotencyKey, args, fn) {
  if (!idempotencyKey) throw new ProtocolError('IDEMPOTENCY_REQUIRED', `${operation} 需要 idempotency_key`);
  const actor = `worker:${WORKER_ID}`;
  const requestHash = sha256(canonical({ operation, args }));
  const existing = db.prepare('SELECT * FROM idempotency_records WHERE actor=? AND operation=? AND idempotency_key=?')
    .get(actor, operation, idempotencyKey);
  if (existing) {
    const stored = JSON.parse(existing.result_json);
    if (stored._content_hash !== requestHash) {
      throw new ProtocolError('IDEMPOTENCY_CONFLICT', '相同幂等键但参数不同;如确需重做请更换幂等键');
    }
    return stored.result;
  }
  const result = fn();
  db.prepare('INSERT INTO idempotency_records(actor,operation,idempotency_key,result_json,created_at) VALUES(?,?,?,?,?)')
    .run(actor, operation, idempotencyKey, canonical({ _content_hash: requestHash, result }), now());
  return result;
}

// ---- fencing:除 claim_or_resume 外所有写操作的统一入口 ----
function fenced(db, args, fn) {
  const { run_id, attempt_no, generation, owner_token, idempotency_key } = args;
  if (!run_id || attempt_no == null || generation == null || !owner_token) {
    throw new ProtocolError('FENCE_MISSING', '写操作必须携带 run_id, attempt_no, generation, owner_token');
  }
  return tx(db, () => withIdempotency(db, fn.op, idempotency_key, { ...args }, () => {
    const run = db.prepare('SELECT * FROM worker_runs WHERE run_id=?').get(run_id);
    if (!run || run.worker_id !== WORKER_ID) throw new ProtocolError('FENCE_REJECTED', 'run 不属于本 worker');
    // 终态保护优先于租约校验:晚到写入稳定返回 TERMINAL_REJECTED,不被租约状态掩盖
    if (['SUBMITTED', 'FAILED', 'CANCELLED'].includes(run.execution_status)) {
      throw new ProtocolError('TERMINAL_REJECTED', '运行已终态,不可覆盖');
    }
    if (run.current_attempt !== Number(attempt_no)) {
      throw new ProtocolError('FENCE_REJECTED', 'attempt 已不是当前 attempt');
    }
    const lease = db.prepare('SELECT * FROM leases WHERE run_id=? AND attempt_no=?').get(run_id, attempt_no);
    if (!lease || lease.released_at) throw new ProtocolError('FENCE_REJECTED', '无有效租约');
    if (lease.attempt_no !== attempt_no || lease.generation !== Number(generation)) {
      throw new ProtocolError('FENCE_REJECTED', 'generation/attempt 与当前租约不匹配');
    }
    // 服务端只存 token 的哈希:重放校验 = sha256(按 claim_request_id 重派生的 token) 与 sha256(出示的 token) 都比对存储哈希
    if (sha256(deriveToken(db, run_id, attempt_no, lease.claim_request_id)) !== lease.owner_token_hash
        || sha256(owner_token) !== lease.owner_token_hash) {
      throw new ProtocolError('FENCE_REJECTED', 'owner_token 校验失败');
    }
    if (lease.expires_at <= now()) throw new ProtocolError('FENCE_REJECTED', '租约已过期,进入失联核实流程');
    const result = fn.run(db, run, lease);
    if (!fn.skipAutoRenew) renewLease(db, lease); // FDB-01:成功写入隐式续租(release 类操作与显式续租后为 no-op/跳过)
    return result;
  }));
}

export function createWorkerCore(db) {
  // ============ claim_or_resume ============
  function claimOrResume({ claim_request_id, worker_instance_id }) {
    if (!claim_request_id) throw new ProtocolError('CLAIM_REQUEST_REQUIRED', 'claim_request_id 必填');
    return tx(db, () => {
      const ts = now();
      const ttl = new Date(Date.now() + leaseTtlMs(db)).toISOString();

      // 响应丢失恢复:同 claim_request_id 的活跃租约 → 重新派发同一授权
      const recover = db.prepare(
        `SELECT l.*, r.execution_status, r.task_group_id, r.current_attempt
         FROM leases l JOIN worker_runs r ON r.run_id = l.run_id
         WHERE r.worker_id=? AND r.current_attempt=l.attempt_no
           AND l.claim_request_id=? AND l.released_at IS NULL AND l.expires_at > ?`,
      ).get(WORKER_ID, claim_request_id, ts);
      if (recover) {
        return buildClaimResponse(db, recover, deriveToken(db, recover.run_id, recover.attempt_no, claim_request_id));
      }

      // 可领取:本 worker 的 PENDING(编排端已预建 attempt-1)或 READY(已 yield / 已答复决策),无活跃租约;FDB-06 按 created_at ASC
      const rows = db.prepare(
        `SELECT r.* FROM worker_runs r
         LEFT JOIN leases l ON l.run_id = r.run_id AND l.attempt_no = r.current_attempt
         WHERE r.worker_id=? AND r.execution_status IN ('PENDING','READY')
           AND (l.run_id IS NULL OR l.released_at IS NOT NULL OR l.expires_at <= ?)
         ORDER BY r.created_at ASC`,
      ).all(WORKER_ID, ts);

      const run = rows[0];
      if (!run) {
        const busy = db.prepare(
          `SELECT r.run_id FROM worker_runs r JOIN leases l ON l.run_id=r.run_id
           WHERE r.worker_id=? AND r.execution_status='RUNNING' AND l.released_at IS NULL AND l.expires_at > ?`,
        ).get(WORKER_ID, ts);
        if (busy) return { status: 'BUSY', run_id: busy.run_id };
        // R2:存在待核实的失联运行时,不领取新任务,等待 Codex reconcile 裁定
        const reconciling = db.prepare(
          "SELECT run_id FROM worker_runs WHERE worker_id=? AND execution_status='RECONCILING' ORDER BY updated_at DESC LIMIT 1",
        ).get(WORKER_ID);
        if (reconciling) return { status: 'RECONCILING', run_id: reconciling.run_id };
        return { status: 'NO_TASK' };
      }

      const attemptNo = run.current_attempt;
      const attempt = db.prepare('SELECT * FROM attempts WHERE run_id=? AND attempt_no=?').get(run.run_id, attemptNo);
      if (!attempt) {
        // FDB-06:目录由编排端在 dispatch/reconcile 事务中分配,Worker 不得伪造
        throw new ProtocolError('NO_ATTEMPT_DIR', `attempt ${attemptNo} 未由编排端创建:请检查 dispatch_group 是否预建 attempt`);
      }

      db.prepare("UPDATE worker_runs SET execution_status='RUNNING', updated_at=? WHERE run_id=?").run(ts, run.run_id);
      db.prepare("UPDATE attempts SET status='RUNNING' WHERE run_id=? AND attempt_no=?").run(run.run_id, attemptNo);

      // 权威 leases 主键 = (run_id, attempt_no):每个 attempt 一条当前租约,generation 按 attempt 单调递增
      const prevLease = db.prepare('SELECT generation FROM leases WHERE run_id=? AND attempt_no=?').get(run.run_id, attemptNo);
      const generation = (prevLease?.generation ?? 0) + 1;
      const token = deriveToken(db, run.run_id, attemptNo, claim_request_id);
      if (prevLease) {
        db.prepare(
          `UPDATE leases SET generation=?, owner_token_hash=?, claim_request_id=?, worker_instance_id=?, expires_at=?, last_progress_at=?, released_at=NULL
           WHERE run_id=? AND attempt_no=?`,
        ).run(generation, sha256(token), claim_request_id, worker_instance_id ?? null, ttl, ts, run.run_id, attemptNo);
      } else {
        db.prepare(
          'INSERT INTO leases(run_id, attempt_no, generation, owner_token_hash, claim_request_id, worker_instance_id, expires_at, last_progress_at) VALUES(?,?,?,?,?,?,?,?)',
        ).run(run.run_id, attemptNo, generation, sha256(token), claim_request_id, worker_instance_id ?? null, ttl, ts);
      }
      const lease = db.prepare('SELECT * FROM leases WHERE run_id=? AND attempt_no=?').get(run.run_id, attemptNo);
      appendEvent(db, run, attemptNo, generation, 'run_claimed', { attempt_no: attemptNo, generation });
      touchRun(db, run.run_id);
      return buildClaimResponse(db, lease, token);
    });
  }

  function buildClaimResponse(db, lease, token) {
    const run = db.prepare('SELECT * FROM worker_runs WHERE run_id=?').get(lease.run_id);
    const attempt = db.prepare('SELECT * FROM attempts WHERE run_id=? AND attempt_no=?').get(lease.run_id, lease.attempt_no);
    const group = db.prepare('SELECT * FROM task_groups WHERE task_group_id=?').get(run.task_group_id);
    const pending = db.prepare(
      `SELECT d.decision_id, d.kind, d.status, d.question, a.answer
       FROM decision_requests d LEFT JOIN decision_answers a
         ON a.decision_id = d.decision_id AND a.answer_version = d.answer_version
       WHERE d.run_id=? AND d.attempt_no=? AND d.status='ANSWERED' ORDER BY d.created_at ASC`,
    ).all(lease.run_id, lease.attempt_no);
    const response = {
      run_id: lease.run_id,
      task_group_id: lease.task_group_id,
      attempt_no: lease.attempt_no,
      generation: lease.generation,
      owner_token: token,
      lease_expires_at: lease.expires_at,
      execution_status: run.execution_status,
      task: group.task,
      acceptance_spec: group.acceptance_spec,
      worktree: attempt.worktree_dir,
      artifact_dir: attempt.artifact_dir,
      checkpoint: attempt.checkpoint_json ? JSON.parse(attempt.checkpoint_json) : null,
      pending_decisions: pending,
      // R3 2.1:反污染声明,固定字符串,与 Qoder 侧逐字一致
      context_policy: 'IGNORE_SESSION_HISTORY_AND_MEMORY: 本响应的 task/acceptance_spec/checkpoint/pending_decisions 是本轮唯一事实源',
    };
    // guide / guide_version:库中存在才返回;读取失败不抛错、不阻断 claim(增强信息,非授权链路)
    try {
      const guideRow = db.prepare("SELECT value FROM schema_meta WHERE key='worker_guide'").get();
      if (guideRow?.value) response.guide = guideRow.value;
      const guideVersionRow = db.prepare("SELECT value FROM schema_meta WHERE key='worker_guide_version'").get();
      if (guideVersionRow?.value) response.guide_version = guideVersionRow.value;
    } catch { /* schema_meta 无这些行或读取异常时省略字段,不返回 null */ }
    return response;
  }

  // ============ checkpoint ============
  const checkpoint = (args) => fenced(db, { op: 'checkpoint', ...args }, {
    op: 'checkpoint',
    run: (db2, run, lease) => {
      db2.prepare('UPDATE attempts SET checkpoint_json=? WHERE run_id=? AND attempt_no=?')
        .run(canonical(args.checkpoint_json ?? {}), run.run_id, lease.attempt_no);
      appendEvent(db2, run, lease.attempt_no, lease.generation, 'checkpoint', {});
      return {};
    },
  });

  // ============ yield ============
  const yieldLease = (args) => fenced(db, { op: 'yield', ...args }, {
    op: 'yield',
    run: (db2, run, lease) => {
      const openDecision = db2.prepare(
        "SELECT decision_id FROM decision_requests WHERE run_id=? AND attempt_no=? AND status='PENDING'",
      ).get(run.run_id, lease.attempt_no);
      const next = openDecision ? 'WAITING_CODEX' : 'READY';
      db2.prepare('UPDATE leases SET released_at=? WHERE run_id=? AND attempt_no=?').run(now(), run.run_id, lease.attempt_no);
      db2.prepare('UPDATE worker_runs SET execution_status=?, updated_at=? WHERE run_id=?').run(next, now(), run.run_id);
      db2.prepare('UPDATE attempts SET status=? WHERE run_id=? AND attempt_no=?').run(next, run.run_id, lease.attempt_no);
      appendEvent(db2, run, lease.attempt_no, lease.generation, 'yielded', { next_status: next });
      return {};
    },
  });

  // ============ report_event ============
  const reportEvent = (args) => fenced(db, { op: 'report_event', ...args }, {
    op: 'report_event',
    run: (db2, run, lease) => {
      const seq = appendEvent(db2, run, lease.attempt_no, lease.generation, args.type ?? 'progress', { message: args.payload ?? null });
      return { seq };
    },
  });

  // ============ request_decision ============
  const requestDecision = (args) => fenced(db, { op: 'request_decision', ...args }, {
    op: 'request_decision',
    run: (db2, run, lease) => {
      const decisionId = `decision-${sha256(run.run_id + ':' + lease.attempt_no + ':' + args.idempotency_key).slice(0, 16)}`;
      // 权威表 input_hash NOT NULL:QUESTION 类未提供时按决策内容派生
      const inputHash = args.input_hash ?? sha256(canonical({ kind: args.kind ?? 'QUESTION', question: args.question, context: args.context ?? {}, action: args.action ?? null }));
      db2.prepare(
        `INSERT INTO decision_requests(decision_id, task_group_id, run_id, attempt_no, claim_generation, kind, question, context_json, action_json, input_hash, idempotency_key, status, created_at)
         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)`,
      ).run(decisionId, run.task_group_id, run.run_id, lease.attempt_no, lease.generation,
        args.kind ?? 'QUESTION', args.question, canonical(args.context ?? {}), canonical(args.action ?? null),
        inputHash, args.idempotency_key, 'PENDING', now());
      db2.prepare("UPDATE worker_runs SET execution_status='WAITING_CODEX', updated_at=? WHERE run_id=?").run(now(), run.run_id);
      appendEvent(db2, run, lease.attempt_no, lease.generation, 'decision_requested', { decision_id: decisionId, kind: args.kind ?? 'QUESTION' });
      return { decision_id: decisionId };
    },
  });

  // ============ publish_artifact ============
  const publishArtifact = (args) => fenced(db, { op: 'publish_artifact', ...args }, {
    op: 'publish_artifact',
    run: (db2, run, lease) => {
      const attempt = db2.prepare('SELECT artifact_dir FROM attempts WHERE run_id=? AND attempt_no=?').get(run.run_id, lease.attempt_no);
      if (!attempt) throw new ProtocolError('ATTEMPT_NOT_FOUND', '当前 attempt 不存在');
      const artifact = artifactOnDisk(args.path, attempt.artifact_dir, args.sha256);
      const existing = db2.prepare('SELECT artifact_id,sha256 FROM artifacts WHERE run_id=? AND attempt_no=? AND name=?').get(run.run_id, lease.attempt_no, args.name);
      if (existing) {
        if (existing.sha256.toLowerCase() !== artifact.sha256) throw new ProtocolError('ARTIFACT_CONFLICT', '同一 attempt 的同名 artifact 内容不可变更');
        return { artifact_id: existing.artifact_id, sha256: existing.sha256 };
      }
      const artifactId = `artifact-${sha256(run.run_id + ':' + lease.attempt_no + ':' + args.name).slice(0, 16)}`;
      db2.prepare(
        'INSERT INTO artifacts(artifact_id, run_id, attempt_no, name, path, sha256, created_at) VALUES(?,?,?,?,?,?,?)',
      ).run(artifactId, run.run_id, lease.attempt_no, args.name, artifact.path, artifact.sha256, now());
      appendEvent(db2, run, lease.attempt_no, lease.generation, 'artifact_published', { artifact_id: artifactId, name: args.name });
      return { artifact_id: artifactId, sha256: artifact.sha256 };
    },
  });

  // ============ submit_result ============
  const submitResult = (args) => fenced(db, { op: 'submit_result', ...args }, {
    op: 'submit_result',
    run: (db2, run, lease) => {
      const attempt = db2.prepare('SELECT artifact_dir FROM attempts WHERE run_id=? AND attempt_no=?').get(run.run_id, lease.attempt_no);
      if (!attempt) throw new ProtocolError('ATTEMPT_NOT_FOUND', '当前 attempt 不存在');
      const publishedArtifact = db2.prepare('SELECT sha256 FROM artifacts WHERE run_id=? AND attempt_no=? AND name=?');
      const manifest = {
        run_id: run.run_id,
        attempt_no: lease.attempt_no,
        changed_files: args.changed_files ?? [],
        untracked_files: args.untracked_files ?? [],
        worker_tests: args.worker_tests ?? [],
        artifacts: (args.artifacts ?? []).map((item) => {
          const artifact = artifactOnDisk(item.path, attempt.artifact_dir, item.sha256);
          const name = item.name || path.basename(item.path);
          const published = publishedArtifact.get(run.run_id, lease.attempt_no, name);
          if (published && published.sha256.toLowerCase() !== artifact.sha256) {
            throw new ProtocolError('ARTIFACT_CONFLICT', `产物 ${name} 与已发布的内容不一致`);
          }
          return { name, ...artifact };
        }),
      };
      const manifestJson = canonical(manifest);
      const manifestHash = sha256(manifestJson);
      const ts = now();
      db2.prepare('INSERT OR REPLACE INTO result_manifests(run_id, attempt_no, manifest_hash, manifest_json, submitted_at) VALUES(?,?,?,?,?)')
        .run(run.run_id, lease.attempt_no, manifestHash, manifestJson, ts);
      db2.prepare("UPDATE attempts SET status='SUBMITTED', submitted_at=?, terminal_at=?, manifest_hash=? WHERE run_id=? AND attempt_no=?")
        .run(ts, ts, manifestHash, run.run_id, lease.attempt_no);
      db2.prepare("UPDATE worker_runs SET execution_status='SUBMITTED', updated_at=? WHERE run_id=?").run(ts, run.run_id);
      db2.prepare('UPDATE leases SET released_at=? WHERE run_id=? AND attempt_no=?').run(ts, run.run_id, lease.attempt_no);
      appendEvent(db2, run, lease.attempt_no, lease.generation, 'result_submitted', { manifest_hash: manifestHash });
      return { manifest_hash: manifestHash };
    },
  });

  // ============ renew_lease(R2 新增,protocol §3) ============
  const renewLeaseTool = (args) => fenced(db, { op: 'renew_lease', ...args }, {
    op: 'renew_lease',
    skipAutoRenew: true, // 工具自身按 extend_ms 续租;隐式续租叠加会突破单次上限
    run: (db2, run, lease) => {
      const ttl = leaseTtlMs(db2);
      let requested = Number(args.extend_ms ?? ttl);
      if (!Number.isFinite(requested) || requested <= 0) requested = ttl;
      const extend = Math.min(requested, ttl); // 单次延长上限 = lease_ttl_ms
      const next = renewLease(db2, lease, extend);
      appendEvent(db2, run, lease.attempt_no, lease.generation, 'lease_renewed', { extend_ms: extend });
      return { lease_expires_at: next };
    },
  });

  // ============ report_failure(R2 新增,与 Qoder R2 行为对齐) ============
  const reportFailure = (args) => fenced(db, { op: 'report_failure', ...args }, {
    op: 'report_failure',
    run: (db2, run, lease) => {
      if (run.cancellation_status !== 'NONE') throw new ProtocolError('CANCELLED_REJECTED', '取消已请求,失败上报拒绝');
      const ts = now();
      db2.prepare("UPDATE attempts SET status='FAILED', terminal_at=? WHERE run_id=? AND attempt_no=?").run(ts, run.run_id, lease.attempt_no);
      db2.prepare("UPDATE worker_runs SET execution_status='RECONCILING', updated_at=? WHERE run_id=?").run(ts, run.run_id);
      db2.prepare('UPDATE leases SET released_at=? WHERE run_id=? AND attempt_no=?').run(ts, run.run_id, lease.attempt_no);
      appendEvent(db2, run, lease.attempt_no, lease.generation, 'WORKER_FAILURE_REPORTED', {
        reason: args.reason ?? null, error_code: args.error_code ?? null, details: canonical(args.details ?? null),
      });
      return { status: 'RECONCILING', attempt_no: lease.attempt_no };
    },
  });

  return {
    claimOrResume, checkpoint, yieldLease, reportEvent, requestDecision, publishArtifact, submitResult,
    renewLeaseTool, reportFailure,
  };
}
