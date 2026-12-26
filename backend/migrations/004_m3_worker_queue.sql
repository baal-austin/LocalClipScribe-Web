-- Local worker queue. Production deployment requires separately provisioned worker role.
-- Existing RLS stays enabled. The test role is created only by test bootstrap.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS lease_token uuid;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS lease_until timestamptz;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS attempt_count integer NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS available_at timestamptz NOT NULL DEFAULT now();
CREATE INDEX IF NOT EXISTS ix_jobs_worker_claim ON jobs(available_at,created_at,id)
 WHERE state='queued' AND deleted_at IS NULL AND source_type='text';
CREATE INDEX IF NOT EXISTS ix_jobs_worker_expiry ON jobs(lease_until)
 WHERE state='running' AND deleted_at IS NULL AND source_type='text';
