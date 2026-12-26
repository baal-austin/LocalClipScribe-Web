-- Local PG18 only. Existing rows are never opted in.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS summary_title varchar(80) NOT NULL DEFAULT '',
 ADD COLUMN IF NOT EXISTS auto_policy varchar(64),
 ADD COLUMN IF NOT EXISTS auto_error varchar(40);
CREATE INDEX IF NOT EXISTS local_auto_pending ON jobs(created_at)
 WHERE auto_policy IS NOT NULL AND deleted_at IS NULL AND state='completed';

CREATE TABLE IF NOT EXISTS local_limits(
 user_id uuid PRIMARY KEY REFERENCES users(id),
 minutes int NOT NULL CHECK(minutes BETWEEN 0 AND 1440),
 summaries int NOT NULL CHECK(summaries BETWEEN 0 AND 500),
 storage_mb int NOT NULL CHECK(storage_mb BETWEEN 0 AND 102400));
ALTER TABLE local_limits ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON local_limits FROM PUBLIC;
DROP POLICY IF EXISTS local_limits_self ON local_limits;
CREATE POLICY local_limits_self ON local_limits FOR SELECT TO app_runtime
 USING(user_id=nullif(current_setting('app.user_id',true),'')::uuid);
GRANT SELECT ON local_limits TO app_runtime;
