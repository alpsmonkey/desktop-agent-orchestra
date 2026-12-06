// ZCode Worker MCP 协议符合性测试
// 运行:node --test test/worker.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { openDb, createWorkerCore, tx } from '../src/core.mjs';

function fixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'zcw-'));
  const dbPath = path.join(dir, 'state.db');
  const db = openDb(dbPath, { bootstrap: true });
  const core = createWorkerCore(db);
  // 模拟 Codex dispatch_group(编排端职责;测试夹具)—— 含预建 attempt-1(FDB-06)
  tx(db, () => {
    db.prepare(
      `INSERT INTO task_groups(task_group_id,dispatch_id,title,task,base_repository,base_commit,acceptance_spec,status,created_at,updated_at)
       VALUES('tg-1','dispatch-1','演示任务','实现 reconcile_entries()','E:/repo','abc123','test_reconcile.py 通过','ACTIVE',datetime('now'),datetime('now'))`,
    ).run();
    db.prepare(
      `INSERT INTO worker_runs(run_id,task_group_id,worker_id,execution_status,created_at,updated_at)
       VALUES('run-zc-1','tg-1','zcode','PENDING','2026-11-28T03:00:00Z','2026-11-28T03:00:00Z')`,
    ).run();
    db.prepare(
      `INSERT INTO attempts(run_id,attempt_no,worktree_dir,artifact_dir,status,started_at)
       VALUES('run-zc-1',1,?,?,'PENDING','2026-11-28T03:00:00Z')`,
    ).run(path.join(dir, 'worktree'), path.join(dir, 'artifacts'));
  });
  fs.mkdirSync(path.join(dir, 'artifacts'), { recursive: true });
  const artifactFile = path.join(dir, 'artifacts', 'report.md');
  fs.writeFileSync(artifactFile, '# report\n');
  return { db, core, dir, artifactFile, runId: 'run-zc-1' };
}

// 模拟 Codex answer_decision(编排端职责)
function codexAnswer(db, decisionId) {
  tx(db, () => {
    db.prepare("INSERT INTO decision_answers(decision_id,answer_version,answer,actor,idempotency_key,created_at) VALUES(?,?,?,?,?,datetime('now'))")
      .run(decisionId, 1, '使用 SQLite', 'codex', `answer-${decisionId}`);
    db.prepare("UPDATE decision_requests SET status='ANSWERED', answer_version=1, answered_at=datetime('now') WHERE decision_id=?")
      .run(decisionId);
    db.prepare("UPDATE worker_runs SET execution_status='READY' WHERE run_id=(SELECT run_id FROM decision_requests WHERE decision_id=?)")
      .run(decisionId);
  });
}

test('E-claim-01 原子领取:首个实例得到租约', () => {
  const { core } = fixture();
  const r = core.claimOrResume({ claim_request_id: 'c1', worker_instance_id: 'inst-A' });
  assert.equal(r.run_id, 'run-zc-1');
  assert.equal(r.attempt_no, 1);
  assert.equal(r.execution_status, 'RUNNING');
  assert.ok(r.owner_token && r.generation === 1);
  assert.equal(r.task, '实现 reconcile_entries()');
});

test('E-claim-02 双实例同时领取:后到者 BUSY,不双执行', () => {
  const { core } = fixture();
  core.claimOrResume({ claim_request_id: 'c1', worker_instance_id: 'inst-A' });
  const second = core.claimOrResume({ claim_request_id: 'c2', worker_instance_id: 'inst-B' });
  assert.equal(second.status, 'BUSY');
});

test('E-claim-03 响应丢失恢复:同 claim_request_id 重发返回同一授权', () => {
  const { core } = fixture();
  const first = core.claimOrResume({ claim_request_id: 'c1', worker_instance_id: 'inst-A' });
  const retry = core.claimOrResume({ claim_request_id: 'c1', worker_instance_id: 'inst-A' });
  assert.equal(retry.generation, first.generation);
  assert.equal(retry.owner_token, first.owner_token);
});

test('E-fence-01 错误 generation 被拒;正确 token 的写入成功', () => {
  const { core, dir } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  core.checkpoint({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'k1', checkpoint_json: { step: 1 } });
  assert.throws(() => core.reportEvent({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation + 5, owner_token: claim.owner_token, idempotency_key: 'k2', type: 'progress' }), /FENCE_REJECTED/);
  assert.throws(() => core.reportEvent({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: 'forged-token', idempotency_key: 'k3', type: 'progress' }), /FENCE_REJECTED/);
  const ev = core.reportEvent({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'k4', type: 'progress', payload: { percent: 50 } });
  assert.ok(ev.seq > 0);
  void dir;
});

test('E-fence-02 过期租约 → FENCE_REJECTED(RECONCILING 前提)', () => {
  const { db, core } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  db.prepare('UPDATE leases SET expires_at=? WHERE run_id=?').run('2020-01-01T00:00:00Z', claim.run_id);
  assert.throws(() => core.reportEvent({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'k1', type: 'progress' }), /FENCE_REJECTED/);
});

test('E-idem-01 幂等:同键同参重放返回原结果;同键异参冲突', () => {
  const { core } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  const a1 = core.checkpoint({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'ck1', checkpoint_json: { step: 1 } });
  const a2 = core.checkpoint({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'ck1', checkpoint_json: { step: 1 } });
  assert.deepEqual(a1, a2);
  assert.throws(() => core.checkpoint({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'ck1', checkpoint_json: { step: 2 } }), /IDEMPOTENCY_CONFLICT/);
});

test('E-yield-01 yield 后新实例领取获得新 generation;答案跨 generation 可消费', () => {
  const { db, core } = fixture();
  const c1 = core.claimOrResume({ claim_request_id: 'c1' });
  const d = core.requestDecision({ run_id: c1.run_id, attempt_no: c1.attempt_no, generation: c1.generation, owner_token: c1.owner_token, idempotency_key: 'q1', kind: 'QUESTION', question: '用什么数据库?' });
  core.yieldLease({ run_id: c1.run_id, attempt_no: c1.attempt_no, generation: c1.generation, owner_token: c1.owner_token, idempotency_key: 'y1' });
  // 期间 Codex 回答(状态机翻转 WAITING_CODEX → READY)
  codexAnswer(db, d.decision_id);
  const c2 = core.claimOrResume({ claim_request_id: 'c2' });
  assert.equal(c2.generation, c1.generation + 1);
  assert.equal(c2.attempt_no, c1.attempt_no);
  assert.equal(c2.pending_decisions.length, 1);
  assert.equal(c2.pending_decisions[0].answer, '使用 SQLite');
});

test('E-term-01 submit_result 终态:SUBMITTED 后一切写被拒(晚到结果防护,终态信号优先)', () => {
  const { core, artifactFile } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  const m = core.submitResult({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 's1', changed_files: ['src/a.py'], worker_tests: [{ command: 'pytest', exit_code: 0 }], artifacts: [{ name: 'report.md', path: artifactFile }] });
  assert.ok(m.manifest_hash);
  assert.throws(() => core.reportEvent({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'late-1', type: 'progress' }), /TERMINAL_REJECTED/);
  assert.throws(() => core.submitResult({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'late-2' }), /TERMINAL_REJECTED/);
});

test('E-art-01 publish_artifact:路径逃逸被拒;合法路径登记并校验哈希', () => {
  const { core, artifactFile, dir } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  const outside = path.join(dir, 'outside.md');
  fs.writeFileSync(outside, 'x');
  assert.throws(() => core.publishArtifact({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'p1', name: 'outside', path: outside }), /PATH_ESCAPE/);
  const badHash = '0'.repeat(64);
  assert.throws(() => core.publishArtifact({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'p2', name: 'report', path: artifactFile, sha256: badHash }), /HASH_MISMATCH/);
  const ok = core.publishArtifact({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'p3', name: 'report', path: artifactFile });
  assert.ok(ok.artifact_id);
});

test('E-renew-01 隐式续租:成功写入后 expires_at 按 max(current, now)+ttl 延长(FDB-01 裁定口径)', (context) => {
  const { db, core } = fixture();
  context.mock.timers.enable({ apis: ['Date'], now: Date.UTC(2030, 0, 1) });
  db.prepare("INSERT OR REPLACE INTO schema_meta(key,value) VALUES('lease_ttl_ms','1000')").run();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  const before = db.prepare('SELECT expires_at FROM leases WHERE run_id=?').get(claim.run_id).expires_at;
  context.mock.timers.tick(30);
  core.checkpoint({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'r1', checkpoint_json: { s: 1 } });
  const after = db.prepare('SELECT expires_at FROM leases WHERE run_id=?').get(claim.run_id).expires_at;
  const delta = Date.parse(after) - Date.parse(before);
  assert.equal(delta, 1000);
});

test('E-renew-02 长活动不被 fence 掉:连续写入持续续租(对齐 Codex test_worker_run_never_fences_out_during_long_activity)', (context) => {
  const { db, core } = fixture();
  context.mock.timers.enable({ apis: ['Date'], now: Date.UTC(2030, 0, 1) });
  db.prepare("INSERT OR REPLACE INTO schema_meta(key,value) VALUES('lease_ttl_ms','50')").run(); // 极短租约
  const claim = core.claimOrResume({ claim_request_id: 'c1' }); // 无隐式续租时 50ms 后必 FENCE
  for (let i = 1; i <= 10; i++) {
    context.mock.timers.tick(15);
    core.reportEvent({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: `e-${i}`, type: 'progress', payload: { i } });
  }
  const lease = db.prepare('SELECT * FROM leases WHERE run_id=?').get(claim.run_id);
  assert.equal(lease.released_at, null);
  assert.equal(lease.expires_at, '2030-01-01T00:00:00.550Z');
});

// ============ R2:renew_lease ============

test('R2-renew-01 正常续租:缺省 extend_ms = lease_ttl_ms', () => {
  const { db, core } = fixture();
  db.prepare("INSERT OR REPLACE INTO schema_meta(key,value) VALUES('lease_ttl_ms','1000')").run();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  const before = db.prepare('SELECT expires_at FROM leases WHERE run_id=? AND attempt_no=?').get(claim.run_id, claim.attempt_no).expires_at;
  const r = core.renewLeaseTool({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'rn1' });
  const after = db.prepare('SELECT expires_at FROM leases WHERE run_id=? AND attempt_no=?').get(claim.run_id, claim.attempt_no).expires_at;
  assert.equal(r.lease_expires_at, after);
  const delta = Date.parse(after) - Date.parse(before);
  assert.ok(delta > 900 && delta < 1100, `增量应≈ttl(1000ms),实测 ${delta}ms`);
});

test('R2-renew-02 extend_ms 超上限被 clamp 为 lease_ttl_ms', () => {
  const { db, core } = fixture();
  db.prepare("INSERT OR REPLACE INTO schema_meta(key,value) VALUES('lease_ttl_ms','1000')").run();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  const before = Date.parse(db.prepare('SELECT expires_at FROM leases WHERE run_id=? AND attempt_no=?').get(claim.run_id, claim.attempt_no).expires_at);
  const r = core.renewLeaseTool({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'rn2', extend_ms: 99999999 });
  const delta = Date.parse(r.lease_expires_at) - before;
  assert.ok(delta > 900 && delta < 1100, `单次上限应为 ttl(1000ms),实测 ${delta}ms`);
});

test('R2-renew-03 fencing:伪造 token 被拒', () => {
  const { core } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  assert.throws(() => core.renewLeaseTool({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: 'forged', idempotency_key: 'rn3' }), /FENCE_REJECTED/);
});

test('R2-renew-04 幂等:同键同参重放返回同一结果;同键异参冲突', () => {
  const { core } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  const a = core.renewLeaseTool({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'rn4' });
  const b = core.renewLeaseTool({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'rn4' });
  assert.equal(a.lease_expires_at, b.lease_expires_at);
  assert.throws(() => core.renewLeaseTool({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'rn4', extend_ms: 500 }), /IDEMPOTENCY_CONFLICT/);
});

// ============ R2:report_failure ============

test('R2-fail-01 失败上报:run→RECONCILING,attempt→FAILED,租约释放,事件写入', () => {
  const { db, core } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  const r = core.reportFailure({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'f1', reason: '编译器崩溃', error_code: 'CC_CRASH', details: { log: 'cc1.log' } });
  assert.deepEqual(r, { status: 'RECONCILING', attempt_no: claim.attempt_no });
  const run = db.prepare('SELECT execution_status FROM worker_runs WHERE run_id=?').get(claim.run_id);
  assert.equal(run.execution_status, 'RECONCILING');
  const attempt = db.prepare('SELECT status, terminal_at FROM attempts WHERE run_id=? AND attempt_no=?').get(claim.run_id, claim.attempt_no);
  assert.equal(attempt.status, 'FAILED');
  assert.ok(attempt.terminal_at);
  const lease = db.prepare('SELECT released_at FROM leases WHERE run_id=? AND attempt_no=?').get(claim.run_id, claim.attempt_no);
  assert.ok(lease.released_at);
  const ev = db.prepare("SELECT type, payload_json FROM events WHERE type='WORKER_FAILURE_REPORTED'").all();
  assert.equal(ev.length, 1);
  assert.match(ev[0].payload_json, /CC_CRASH/);
});

test('R2-fail-02 幂等:同键同参重放返回原结果且不重复写事件;同键异参冲突', () => {
  const { db, core } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  const a = core.reportFailure({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'f1', reason: '同一原因' });
  const b = core.reportFailure({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'f1', reason: '同一原因' });
  assert.deepEqual(a, b);
  assert.equal(db.prepare("SELECT COUNT(*) AS c FROM events WHERE type='WORKER_FAILURE_REPORTED'").get().c, 1);
  assert.throws(() => core.reportFailure({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'f1', reason: '不同原因' }), /IDEMPOTENCY_CONFLICT/);
});

test('R2-fail-03 cancellation != NONE → CANCELLED_REJECTED', () => {
  const { db, core } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  db.prepare("UPDATE worker_runs SET cancellation_status='REQUESTED' WHERE run_id=?").run(claim.run_id);
  assert.throws(() => core.reportFailure({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'f1', reason: 'x' }), /CANCELLED_REJECTED/);
});

test('R2-fail-04 已 SUBMITTED → TERMINAL_REJECTED', () => {
  const { core, dir } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  const f = path.join(dir, 'artifacts', 'report.md');
  core.submitResult({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 's1', artifacts: [{ name: 'report.md', path: f }] });
  assert.throws(() => core.reportFailure({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'f1', reason: 'x' }), /TERMINAL_REJECTED/);
});

// ============ R2:publish_artifact 重发布 / claim RECONCILING ============

test('R2-art-01 同名不同内容 artifact 被拒绝', () => {
  const { db, core, artifactFile } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  const p1 = core.publishArtifact({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'pa1', name: 'report.md', path: artifactFile });
  const h1 = db.prepare('SELECT sha256 FROM artifacts WHERE artifact_id=?').get(p1.artifact_id).sha256;
  const same = core.publishArtifact({ ...claim, idempotency_key: 'pa-same', name: 'report.md', path: artifactFile });
  assert.deepEqual(same, p1);
  fs.writeFileSync(artifactFile, '# report v2\n');
  assert.throws(() => core.publishArtifact({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'pa2', name: 'report.md', path: artifactFile }), /ARTIFACT_CONFLICT/);
  assert.equal(db.prepare('SELECT sha256 FROM artifacts WHERE artifact_id=?').get(p1.artifact_id).sha256, h1);
  assert.throws(() => core.submitResult({ ...claim, idempotency_key: 'submit-conflict', artifacts: [{ name: 'report.md', path: artifactFile }] }), /ARTIFACT_CONFLICT/);
});

test('publish and submit reject files outside the attempt after resolving the path', () => {
  const { core, dir, db } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'path-check' });
  const outsideDir = path.join(dir, 'outside');
  fs.mkdirSync(outsideDir);
  fs.writeFileSync(path.join(outsideDir, 'sample.txt'), 'outside');
  const alias = path.join(claim.artifact_dir, 'outside-link');
  fs.symlinkSync(outsideDir, alias, process.platform === 'win32' ? 'junction' : 'dir');
  const candidates = [
    `${claim.artifact_dir}${path.sep}..${path.sep}outside${path.sep}sample.txt`,
    path.join(alias, 'sample.txt'),
  ];
  for (const [index, candidate] of candidates.entries()) {
    const artifact = { name: 'outside', path: candidate };
    assert.throws(() => core.publishArtifact({ ...claim, ...artifact, idempotency_key: `publish-${index}` }), /PATH_ESCAPE/);
    assert.throws(() => core.submitResult({ ...claim, artifacts: [artifact], idempotency_key: `submit-${index}` }), /PATH_ESCAPE/);
  }
  assert.equal(db.prepare('SELECT COUNT(*) AS count FROM artifacts').get().count, 0);
  assert.equal(db.prepare('SELECT COUNT(*) AS count FROM result_manifests').get().count, 0);
});

test('startup accepts legacy database versions and rejects an unknown version', () => {
  const { db, dir } = fixture();
  const dbPath = path.join(dir, 'state.db');
  db.prepare("UPDATE schema_meta SET value='1.0.0' WHERE key='protocol_version'").run();
  openDb(dbPath).close();
  db.prepare("UPDATE schema_meta SET value='99.0.0' WHERE key='protocol_version'").run();
  assert.throws(() => openDb(dbPath), /PROTOCOL_INCOMPATIBLE/);
});

test('R2-claim-04 存在 RECONCILING 运行时 claim 返回 RECONCILING 状态', () => {
  const { db, core } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  core.reportFailure({ run_id: claim.run_id, attempt_no: claim.attempt_no, generation: claim.generation, owner_token: claim.owner_token, idempotency_key: 'f1', reason: 'x' });
  const r = core.claimOrResume({ claim_request_id: 'c2' });
  assert.deepEqual(r, { status: 'RECONCILING', run_id: claim.run_id });
});

// ============ R3:claim 指南透传 + 反污染声明 ============

test('R3-claim-01 claim 携带 context_policy 固定串 + guide/guide_version(库中存在时)', () => {
  const { db, core } = fixture();
  db.prepare("INSERT OR REPLACE INTO schema_meta(key,value) VALUES('worker_guide','1. 领取后只看本响应字段;2. 不得读会话历史')").run();
  db.prepare("INSERT OR REPLACE INTO schema_meta(key,value) VALUES('worker_guide_version','1.1.0')").run();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  assert.equal(claim.context_policy, 'IGNORE_SESSION_HISTORY_AND_MEMORY: 本响应的 task/acceptance_spec/checkpoint/pending_decisions 是本轮唯一事实源');
  assert.equal(claim.guide_version, '1.1.0');
  assert.ok(claim.guide && claim.guide.length > 0);
  // 其余字段不受影响
  assert.equal(claim.run_id, 'run-zc-1');
  assert.ok(claim.owner_token);
});

test('R3-claim-02 库中无 guide 行 → 字段省略(不返回 null),context_policy 仍恒在', () => {
  const { core } = fixture();
  const claim = core.claimOrResume({ claim_request_id: 'c1' });
  assert.equal(claim.context_policy, 'IGNORE_SESSION_HISTORY_AND_MEMORY: 本响应的 task/acceptance_spec/checkpoint/pending_decisions 是本轮唯一事实源');
  assert.equal('guide' in claim, false);
  assert.equal('guide_version' in claim, false);
});
