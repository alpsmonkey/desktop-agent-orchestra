-- 开发夹具 DDL —— 已对齐 Codex 权威 schema(orchestration_mcp/db.py MIGRATIONS,2026-11-28 实测 introspection)
-- 仅用于本地测试;生产禁止 bootstrap,连接编排端已初始化的 state.db
-- 对应 protocol_version 1.0.0 / schema_version 1

CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_groups (
  task_group_id    TEXT PRIMARY KEY,
  dispatch_id      TEXT,
  title            TEXT NOT NULL,
  task             TEXT NOT NULL,
  base_repository  TEXT NOT NULL,
  base_commit      TEXT NOT NULL,
  acceptance_spec  TEXT NOT NULL,
  status           TEXT NOT NULL DEFAULT 'ACTIVE',
  hard_deadline_at TEXT,
  queue_deadline_at TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS worker_runs (
  run_id              TEXT PRIMARY KEY,
  task_group_id       TEXT NOT NULL,
  worker_id           TEXT NOT NULL,
  current_attempt     INTEGER NOT NULL DEFAULT 0,
  execution_status    TEXT NOT NULL DEFAULT 'PENDING',
  verification_status TEXT NOT NULL DEFAULT 'NOT_STARTED',
  cancellation_status TEXT NOT NULL DEFAULT 'NONE',
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL
);

-- dispatch/reconcile 预建(FDB-06):目录由编排端分配,Worker 只读
CREATE TABLE IF NOT EXISTS attempts (
  run_id          TEXT NOT NULL,
  attempt_no      INTEGER NOT NULL,
  worktree_dir    TEXT NOT NULL,
  artifact_dir    TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'RUNNING',
  checkpoint_json TEXT,
  started_at      TEXT NOT NULL,
  submitted_at    TEXT,
  terminal_at     TEXT,
  manifest_hash   TEXT,
  PRIMARY KEY (run_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS leases (
  run_id             TEXT NOT NULL,
  attempt_no         INTEGER NOT NULL,
  generation         INTEGER NOT NULL,
  owner_token_hash   TEXT NOT NULL,
  claim_request_id   TEXT NOT NULL,
  worker_instance_id TEXT,
  expires_at         TEXT NOT NULL,
  last_progress_at   TEXT,
  released_at        TEXT,
  PRIMARY KEY (run_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS events (
  seq           INTEGER PRIMARY KEY AUTOINCREMENT,
  task_group_id TEXT NOT NULL,
  run_id        TEXT NOT NULL,
  attempt_no    INTEGER NOT NULL,
  generation    INTEGER NOT NULL,
  type          TEXT NOT NULL,
  payload_json  TEXT NOT NULL DEFAULT '{}',
  created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decision_requests (
  decision_id     TEXT PRIMARY KEY,
  task_group_id   TEXT NOT NULL,
  run_id          TEXT NOT NULL,
  attempt_no      INTEGER NOT NULL,
  claim_generation INTEGER NOT NULL,
  kind            TEXT NOT NULL CHECK (kind IN ('QUESTION','APPROVAL')),
  question        TEXT NOT NULL,
  context_json    TEXT NOT NULL DEFAULT '{}',
  action_json     TEXT,
  input_hash      TEXT,
  idempotency_key TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','ANSWERED','EXPIRED','CANCELLED')),
  answer_version  INTEGER NOT NULL DEFAULT 0,
  created_at      TEXT NOT NULL,
  answered_at     TEXT
);

CREATE TABLE IF NOT EXISTS decision_answers (
  decision_id    TEXT NOT NULL,
  answer_version INTEGER NOT NULL,
  answer         TEXT NOT NULL,
  actor          TEXT NOT NULL,
  idempotency_key TEXT,
  created_at     TEXT NOT NULL,
  PRIMARY KEY (decision_id, answer_version)
);

CREATE TABLE IF NOT EXISTS artifacts (
  artifact_id TEXT PRIMARY KEY,
  run_id      TEXT NOT NULL,
  attempt_no  INTEGER NOT NULL,
  name        TEXT NOT NULL,
  path        TEXT NOT NULL,
  sha256      TEXT NOT NULL,
  created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS result_manifests (
  run_id        TEXT NOT NULL,
  attempt_no    INTEGER NOT NULL,
  manifest_hash TEXT NOT NULL,
  manifest_json TEXT NOT NULL,
  submitted_at  TEXT NOT NULL,
  PRIMARY KEY (run_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS verification_records (
  verification_id TEXT PRIMARY KEY,
  run_id          TEXT NOT NULL,
  attempt_no      INTEGER NOT NULL,
  verdict         TEXT NOT NULL,
  command         TEXT NOT NULL,
  exit_code       INTEGER,
  environment     TEXT,
  log_summary     TEXT,
  idempotency_key TEXT,
  created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency_records (
  actor           TEXT NOT NULL,
  operation       TEXT NOT NULL,
  idempotency_key TEXT NOT NULL,
  result_json     TEXT NOT NULL,
  created_at      TEXT NOT NULL,
  PRIMARY KEY (actor, operation, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_events_tg ON events(task_group_id, seq);
CREATE INDEX IF NOT EXISTS idx_runs_worker ON worker_runs(worker_id, execution_status);
