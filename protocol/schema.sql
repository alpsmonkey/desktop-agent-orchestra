-- 开发夹具 DDL —— 对齐 Codex 权威 orchestration_mcp/db.py 的 MIGRATIONS v1
-- 生产模式禁止 bootstrap；只连接由编排端迁移过的 state.db
-- protocol_version 1.0.0 / schema_version 1

CREATE TABLE IF NOT EXISTS schema_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_groups (
  task_group_id TEXT PRIMARY KEY,
  dispatch_id TEXT UNIQUE NOT NULL,
  title TEXT NOT NULL,
  task TEXT NOT NULL,
  base_repository TEXT NOT NULL,
  base_commit TEXT NOT NULL,
  acceptance_spec TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'ACTIVE',
  hard_deadline_at TEXT,
  queue_deadline_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS worker_runs (
  run_id TEXT PRIMARY KEY,
  task_group_id TEXT NOT NULL REFERENCES task_groups(task_group_id),
  worker_id TEXT NOT NULL,
  current_attempt INTEGER NOT NULL DEFAULT 1,
  execution_status TEXT NOT NULL DEFAULT 'PENDING',
  verification_status TEXT NOT NULL DEFAULT 'NOT_STARTED',
  cancellation_status TEXT NOT NULL DEFAULT 'NONE',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(task_group_id, worker_id)
);

CREATE TABLE IF NOT EXISTS attempts (
  run_id TEXT NOT NULL REFERENCES worker_runs(run_id),
  attempt_no INTEGER NOT NULL,
  worktree_dir TEXT NOT NULL,
  artifact_dir TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING',
  checkpoint_json TEXT NOT NULL DEFAULT '{}',
  started_at TEXT,
  submitted_at TEXT,
  terminal_at TEXT,
  manifest_hash TEXT,
  PRIMARY KEY(run_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS leases (
  run_id TEXT NOT NULL REFERENCES worker_runs(run_id),
  attempt_no INTEGER NOT NULL,
  generation INTEGER NOT NULL,
  owner_token_hash TEXT,
  claim_request_id TEXT UNIQUE,
  worker_instance_id TEXT,
  expires_at TEXT NOT NULL,
  last_progress_at TEXT,
  released_at TEXT,
  PRIMARY KEY(run_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  task_group_id TEXT NOT NULL,
  run_id TEXT,
  attempt_no INTEGER,
  generation INTEGER,
  type TEXT NOT NULL,
  payload_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decision_requests (
  decision_id TEXT PRIMARY KEY,
  task_group_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  attempt_no INTEGER NOT NULL,
  claim_generation INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('QUESTION','APPROVAL')),
  question TEXT NOT NULL,
  context_json TEXT NOT NULL DEFAULT '{}',
  action_json TEXT NOT NULL DEFAULT '{}',
  input_hash TEXT NOT NULL,
  idempotency_key TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING',
  answer_version INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  answered_at TEXT,
  UNIQUE(run_id, attempt_no, idempotency_key)
);

CREATE TABLE IF NOT EXISTS decision_answers (
  decision_id TEXT NOT NULL REFERENCES decision_requests(decision_id),
  answer_version INTEGER NOT NULL,
  answer TEXT NOT NULL,
  actor TEXT NOT NULL DEFAULT 'codex',
  idempotency_key TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY(decision_id, answer_version)
);

CREATE TABLE IF NOT EXISTS artifacts (
  artifact_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  attempt_no INTEGER NOT NULL,
  name TEXT NOT NULL,
  path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(run_id, attempt_no, name)
);

CREATE TABLE IF NOT EXISTS result_manifests (
  run_id TEXT NOT NULL,
  attempt_no INTEGER NOT NULL,
  manifest_hash TEXT NOT NULL,
  manifest_json TEXT NOT NULL,
  submitted_at TEXT NOT NULL,
  PRIMARY KEY(run_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS verification_records (
  verification_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  attempt_no INTEGER NOT NULL,
  verdict TEXT NOT NULL,
  command TEXT NOT NULL,
  exit_code INTEGER,
  environment TEXT,
  log_summary TEXT,
  idempotency_key TEXT UNIQUE,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency_records (
  actor TEXT NOT NULL,
  operation TEXT NOT NULL,
  idempotency_key TEXT NOT NULL,
  result_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  PRIMARY KEY(actor, operation, idempotency_key)
);

CREATE TABLE IF NOT EXISTS coordinator_ticks (
  coordinator_tick_id TEXT PRIMARY KEY,
  status TEXT NOT NULL DEFAULT 'ACTIVE',
  lease_owner TEXT,
  lease_expires_at TEXT,
  created_at TEXT NOT NULL,
  completed_at TEXT
);

CREATE TABLE IF NOT EXISTS coordinator_leases (
  lease_key TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS server_secrets (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reconcile_decisions (
  reconcile_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  attempt_no INTEGER NOT NULL,
  decision TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  idempotency_key TEXT UNIQUE,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_worker_runs_group ON worker_runs(task_group_id);
CREATE INDEX IF NOT EXISTS idx_events_group ON events(task_group_id, seq);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, attempt_no);
CREATE INDEX IF NOT EXISTS idx_decisions_run ON decision_requests(run_id, attempt_no, status);
CREATE INDEX IF NOT EXISTS idx_idempotency_lookup ON idempotency_records(actor, operation, idempotency_key);