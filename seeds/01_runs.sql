-- Celesto Sandbox Control Plane Run Ledger Schema & Initial Seed
-- Automatically executed on PostgreSQL container initialization via /docker-entrypoint-initdb.d/

CREATE TABLE IF NOT EXISTS runs (
    run_id VARCHAR(128) PRIMARY KEY,
    sandbox_name VARCHAR(128) NOT NULL,
    problem_id VARCHAR(128) NOT NULL,
    state VARCHAR(32) NOT NULL,
    execution_target VARCHAR(64) NOT NULL,
    command TEXT,
    output TEXT,
    error TEXT,
    metadata JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMPTZ,
    idempotency_key VARCHAR(128) UNIQUE
);

CREATE INDEX IF NOT EXISTS idx_runs_sandbox_name ON runs(sandbox_name);
CREATE INDEX IF NOT EXISTS idx_runs_state ON runs(state);
CREATE INDEX IF NOT EXISTS idx_runs_created_at ON runs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_idempotency ON runs(idempotency_key);

-- Initial seed record required by Partnr evaluation contract
INSERT INTO runs (
    run_id,
    sandbox_name,
    problem_id,
    state,
    execution_target,
    command,
    output,
    created_at,
    completed_at
) VALUES (
    'run-seeddemo1',
    'sbx-seeddemo1',
    'seed-problem-001',
    'succeeded',
    'celesto_sandbox',
    'echo "Celesto seed demo ready"',
    'Celesto seed demo ready\n',
    CURRENT_TIMESTAMP,
    CURRENT_TIMESTAMP
)
ON CONFLICT (run_id) DO NOTHING;
