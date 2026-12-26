-- M3-04 task API fields. Existing tenant RLS policy remains in force.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS source_type text NOT NULL DEFAULT 'text';
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS source_url text;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS title text;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS progress smallint NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS error_code text;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS cancel_requested_at timestamptz;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS idempotency_key varchar(128);
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_source_type_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_source_type_check CHECK (source_type IN ('text','upload','url'));
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_progress_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_progress_check CHECK (progress BETWEEN 0 AND 100);
CREATE UNIQUE INDEX IF NOT EXISTS ux_jobs_user_idempotency ON jobs(user_id,idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_jobs_user_state_created ON jobs(user_id,state,created_at DESC) WHERE deleted_at IS NULL;
