-- Only for the dedicated beta database after business migrations 001-009.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO app_runtime,app_worker;
GRANT SELECT,INSERT,UPDATE ON users,auth_sessions,email_tokens,jobs TO app_runtime;
GRANT SELECT,INSERT ON documents,assets TO app_runtime;
GRANT SELECT ON segments TO app_runtime;
GRANT SELECT,UPDATE ON jobs TO app_worker;
GRANT SELECT ON documents TO app_worker;
GRANT UPDATE(state) ON assets TO app_worker;
CREATE POLICY worker_text ON jobs TO app_worker USING(source_type='text' AND deleted_at IS NULL);
CREATE POLICY worker_manual ON documents FOR SELECT TO app_worker USING(kind='raw');
CREATE POLICY worker_media_expiry ON assets TO app_worker USING(true) WITH CHECK(true);

CREATE TABLE invitations(
 digest char(64) PRIMARY KEY, email text UNIQUE NOT NULL,
 expires_at timestamptz NOT NULL, claimed_at timestamptz);
GRANT SELECT,UPDATE(claimed_at) ON invitations TO app_runtime;

CREATE TABLE worker_status(kind text PRIMARY KEY, valid_until timestamptz NOT NULL);
GRANT SELECT ON worker_status TO app_runtime;
GRANT SELECT,INSERT,UPDATE ON worker_status TO app_worker;
CREATE TABLE daily_asr(
 user_id uuid NOT NULL REFERENCES users, day date NOT NULL,
 duration_ms bigint NOT NULL CHECK(duration_ms>0), PRIMARY KEY(user_id,day));
ALTER TABLE daily_asr ENABLE ROW LEVEL SECURITY;
ALTER TABLE daily_asr FORCE ROW LEVEL SECURITY;
CREATE POLICY own_asr ON daily_asr TO app_runtime USING(user_id=nullif(current_setting('app.user_id',true),'')::uuid);
GRANT SELECT,INSERT,UPDATE ON daily_asr TO app_runtime;

-- Money is integer billionths of one USD. The global ceiling is cumulative.
CREATE TABLE llm_budget(
 id boolean PRIMARY KEY CHECK(id), committed bigint NOT NULL CHECK(committed>=0),
 frozen boolean NOT NULL DEFAULT false);
INSERT INTO llm_budget VALUES(true,0,false);
GRANT SELECT,UPDATE ON llm_budget TO app_runtime,app_worker;
CREATE TABLE summary_runs(
 id uuid PRIMARY KEY,user_id uuid NOT NULL,job_id uuid NOT NULL,
 fingerprint char(64) NOT NULL, policy char(64) NOT NULL,
 endpoint text NOT NULL,model text NOT NULL,consented_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 input_rate bigint NOT NULL,output_rate bigint NOT NULL,reserved bigint NOT NULL CHECK(reserved>0),
 input_tokens bigint, output_tokens bigint, charged bigint CHECK(charged>=0),
 state text NOT NULL CHECK(state IN ('queued','running','completed','cancelled','failed','uncertain')),
 dispatched_at timestamptz,finished_at timestamptz, error_code text,
 FOREIGN KEY(user_id,job_id) REFERENCES jobs(user_id,id));
CREATE UNIQUE INDEX summary_active ON summary_runs(job_id) WHERE state IN ('queued','running','completed');
CREATE INDEX summary_usage ON summary_runs(user_id,consented_at DESC);
ALTER TABLE summary_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE summary_runs FORCE ROW LEVEL SECURITY;
CREATE POLICY own_runs ON summary_runs TO app_runtime USING(user_id=nullif(current_setting('app.user_id',true),'')::uuid);
CREATE POLICY worker_runs ON summary_runs TO app_worker USING(true);
GRANT SELECT,INSERT,UPDATE(state,charged,finished_at,error_code,input_tokens,output_tokens) ON summary_runs TO app_runtime;
GRANT SELECT,UPDATE ON summary_runs TO app_worker;
CREATE POLICY worker_summary ON documents FOR INSERT TO app_worker
 WITH CHECK(kind='summary' AND EXISTS(SELECT 1 FROM summary_runs r WHERE r.job_id=documents.job_id
   AND r.user_id=documents.user_id AND r.state='running'));
