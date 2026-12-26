-- New CPU-only experiment records. Apply once in administrator transaction after backup.
CREATE SCHEMA lcs_manager_lab;
REVOKE ALL ON SCHEMA lcs_manager_lab FROM PUBLIC;
CREATE TABLE lcs_manager_lab.job_allowlist (
 user_id uuid NOT NULL,
 job_id uuid PRIMARY KEY,
 FOREIGN KEY(user_id,job_id) REFERENCES public.jobs(user_id,id) ON DELETE CASCADE
);
CREATE TABLE lcs_manager_lab.receipts (
 user_id uuid NOT NULL,
 job_id uuid NOT NULL REFERENCES lcs_manager_lab.job_allowlist(job_id) ON DELETE CASCADE,
 claim_token uuid NOT NULL,
 claim_generation integer NOT NULL CHECK(claim_generation>0),
 plan_sha256 text NOT NULL CHECK(plan_sha256 ~ '^[0-9a-f]{64}$'),
 manager_generation uuid NOT NULL,
 worker_instance_id uuid NOT NULL,
 request_id uuid NOT NULL UNIQUE,
 test_only boolean NOT NULL CHECK(test_only),
 fake_result text NOT NULL CHECK(fake_result='CPU_TEST_ONLY'),
 pcm_manifest jsonb NOT NULL CHECK(jsonb_typeof(pcm_manifest)='array' AND octet_length(pcm_manifest::text)<=65536),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(job_id,claim_token),
 FOREIGN KEY(user_id,job_id) REFERENCES public.jobs(user_id,id) ON DELETE CASCADE
);
ALTER TABLE lcs_manager_lab.job_allowlist ENABLE ROW LEVEL SECURITY;
ALTER TABLE lcs_manager_lab.job_allowlist FORCE ROW LEVEL SECURITY;
ALTER TABLE lcs_manager_lab.receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE lcs_manager_lab.receipts FORCE ROW LEVEL SECURITY;
GRANT USAGE ON SCHEMA lcs_manager_lab TO app_worker;
GRANT SELECT ON lcs_manager_lab.job_allowlist TO app_worker;
GRANT SELECT,INSERT ON lcs_manager_lab.receipts TO app_worker;
CREATE POLICY lab_jobs_read ON lcs_manager_lab.job_allowlist FOR SELECT TO app_worker
 USING(user_id=NULLIF(current_setting('app.user_id',true),'')::uuid);
CREATE POLICY lab_receipts_read ON lcs_manager_lab.receipts FOR SELECT TO app_worker
 USING(user_id=NULLIF(current_setting('app.user_id',true),'')::uuid);
CREATE POLICY lab_receipts_insert ON lcs_manager_lab.receipts FOR INSERT TO app_worker
 WITH CHECK(user_id=NULLIF(current_setting('app.user_id',true),'')::uuid AND EXISTS (
  SELECT 1 FROM public.jobs j JOIN lcs_manager_lab.job_allowlist a ON a.job_id=j.id AND a.user_id=j.user_id
   JOIN lcs_manager_auth.claim_bindings b ON b.job_id=j.id AND b.user_id=j.user_id AND b.claim_token=j.lease_token
  WHERE j.id=receipts.job_id AND j.user_id=receipts.user_id AND j.state='running'
    AND j.source_type='upload' AND j.asr_engine='paraformer' AND j.cancel_requested_at IS NULL
    AND j.deleted_at IS NULL AND j.lease_until>clock_timestamp() AND j.lease_token=receipts.claim_token
    AND j.attempt_count=receipts.claim_generation AND b.claim_generation=receipts.claim_generation
    AND b.plan_sha256=receipts.plan_sha256 AND b.manager_generation=receipts.manager_generation
    AND b.worker_instance_id=receipts.worker_instance_id));
