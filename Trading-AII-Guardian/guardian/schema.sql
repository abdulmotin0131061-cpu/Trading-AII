-- Guardian-owned database schema. Never run this against the live Trading-AII database.
CREATE TABLE IF NOT EXISTS guardian_trace_events (
    event_id UUID PRIMARY KEY,
    trace_id UUID NOT NULL,
    parent_event_id UUID NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    event_type TEXT NOT NULL,
    component TEXT NOT NULL,
    operation TEXT NOT NULL,
    symbol TEXT NULL,
    timeframe TEXT NULL,
    code_version TEXT NULL,
    status TEXT NOT NULL,
    duration_ms DOUBLE PRECISION NULL,
    payload JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_guardian_trace_trace_id ON guardian_trace_events(trace_id);
CREATE INDEX IF NOT EXISTS idx_guardian_trace_occurred_at ON guardian_trace_events(occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_guardian_trace_symbol_time ON guardian_trace_events(symbol, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_guardian_trace_component ON guardian_trace_events(component, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_guardian_trace_pending_outcomes
    ON guardian_trace_events(component, occurred_at ASC, trace_id);

CREATE TABLE IF NOT EXISTS guardian_issues (
    issue_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    title TEXT NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    acknowledged_at TIMESTAMPTZ NULL,
    user_reported_fixed_at TIMESTAMPTZ NULL,
    resolved_at TIMESTAMPTZ NULL,
    evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    user_decisions JSONB NOT NULL DEFAULT '[]'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_guardian_issues_status ON guardian_issues(status, severity);

CREATE TABLE IF NOT EXISTS guardian_notification_log (
    issue_id TEXT PRIMARY KEY,
    last_sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS guardian_daily_reports (
    report_date DATE PRIMARY KEY,
    timezone TEXT NOT NULL DEFAULT 'Asia/Dhaka',
    generated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    telegram_sent_at TIMESTAMPTZ NULL,
    delivery_attempts INTEGER NOT NULL DEFAULT 0,
    report JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS guardian_code_snapshots (
    snapshot_id BIGSERIAL PRIMARY KEY,
    repository TEXT NOT NULL,
    git_ref TEXT NULL,
    commit_sha TEXT NULL,
    file_manifest JSONB NOT NULL,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS guardian_runtime_state (
    state_key TEXT PRIMARY KEY,
    state_value TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE guardian_issues ADD COLUMN IF NOT EXISTS user_reported_fixed_at TIMESTAMPTZ NULL;

ALTER TABLE guardian_daily_reports ADD COLUMN IF NOT EXISTS telegram_sent_at TIMESTAMPTZ NULL;
ALTER TABLE guardian_daily_reports ADD COLUMN IF NOT EXISTS delivery_attempts INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS guardian_validation_runs (
    validation_id BIGSERIAL PRIMARY KEY,
    run_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    proposal_id TEXT NULL,
    source_commit_sha TEXT NULL,
    dataset_sha256 TEXT NULL,
    reproducible BOOLEAN NULL,
    report JSONB NOT NULL
);
ALTER TABLE guardian_validation_runs ADD COLUMN IF NOT EXISTS proposal_id TEXT NULL;
ALTER TABLE guardian_validation_runs ADD COLUMN IF NOT EXISTS source_commit_sha TEXT NULL;
ALTER TABLE guardian_validation_runs ADD COLUMN IF NOT EXISTS dataset_sha256 TEXT NULL;
ALTER TABLE guardian_validation_runs ADD COLUMN IF NOT EXISTS reproducible BOOLEAN NULL;
CREATE INDEX IF NOT EXISTS idx_guardian_validation_run_at
    ON guardian_validation_runs(run_at DESC);

CREATE TABLE IF NOT EXISTS guardian_improvement_proposals (
    proposal_id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL,
    title TEXT NOT NULL,
    rationale TEXT NOT NULL,
    proposed_action TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    validation_plan JSONB NOT NULL,
    evidence JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    user_decisions JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_guardian_proposals_status
    ON guardian_improvement_proposals(status, updated_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_guardian_one_active_proposal_per_issue
    ON guardian_improvement_proposals(issue_id)
    WHERE status IN ('draft', 'approved_for_testing', 'testing');


CREATE TABLE IF NOT EXISTS guardian_purpose_inventories (
    inventory_id BIGSERIAL PRIMARY KEY,
    repository TEXT NOT NULL,
    git_ref TEXT NOT NULL,
    source_path TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    inventory JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(repository, git_ref, source_path, commit_sha)
);
CREATE INDEX IF NOT EXISTS idx_guardian_purpose_inventory_latest
    ON guardian_purpose_inventories(repository, git_ref, source_path, created_at DESC);


-- Append-only, allow-listed issue audit memory. Unique event keys make retries idempotent.
CREATE TABLE IF NOT EXISTS guardian_audit_memory (
    memory_id BIGSERIAL PRIMARY KEY,
    issue_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    event_kind TEXT NOT NULL,
    event_key TEXT NOT NULL UNIQUE,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_guardian_memory_issue_time
    ON guardian_audit_memory(issue_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_guardian_memory_fingerprint_time
    ON guardian_audit_memory(fingerprint, created_at DESC);

-- Read-only virtual paper ledger; one row per source signal trace.
-- It records only a signal whose source outcome transaction was committed.
CREATE TABLE IF NOT EXISTS guardian_paper_observations (
    trace_id UUID PRIMARY KEY,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY','SELL')),
    timeframe TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('BUY','SELL')),
    result TEXT NOT NULL CHECK (result IN ('WIN','LOSS','DRAW')),
    entry_price DOUBLE PRECISION NOT NULL CHECK (entry_price > 0),
    exit_price DOUBLE PRECISION NOT NULL CHECK (exit_price > 0),
    gross_return_percent DOUBLE PRECISION NOT NULL,
    result_integrity TEXT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    combined_confidence DOUBLE PRECISION NULL,
    source TEXT NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_guardian_paper_observations_time
    ON guardian_paper_observations(occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_guardian_paper_observations_integrity_time
    ON guardian_paper_observations(result_integrity, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_guardian_paper_observations_market
    ON guardian_paper_observations(symbol, timeframe, occurred_at DESC);


-- Explicit payout/cost assumptions are append-only and separate from observed outcomes.
-- They are never inferred from a signal or overwritten on retry.
CREATE TABLE IF NOT EXISTS guardian_paper_economic_terms (
    trace_id UUID PRIMARY KEY REFERENCES guardian_paper_observations(trace_id),
    stake DOUBLE PRECISION NOT NULL CHECK (stake > 0 AND stake < 'Infinity'::double precision),
    payout_rate DOUBLE PRECISION NOT NULL CHECK (payout_rate >= 0 AND payout_rate < 'Infinity'::double precision),
    fee DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK (fee >= 0 AND fee < 'Infinity'::double precision),
    slippage_bps DOUBLE PRECISION NOT NULL DEFAULT 0
        CHECK (slippage_bps >= 0 AND slippage_bps <= 10000 AND slippage_bps < 'Infinity'::double precision),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
