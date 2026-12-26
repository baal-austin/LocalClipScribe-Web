-- GPU control metadata is not a business-data capability. Apply once after backup.
CREATE ROLE lcs_manager_gpu_controller NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
GRANT USAGE ON SCHEMA public TO lcs_manager_gpu_controller;
GRANT SELECT,INSERT,UPDATE ON public.gpu_admission TO lcs_manager_gpu_controller;
CREATE TABLE lcs_manager_auth.real_job_allowlist (
 user_id uuid NOT NULL,
 job_id uuid PRIMARY KEY,
 FOREIGN KEY(user_id,job_id) REFERENCES public.jobs(user_id,id) ON DELETE CASCADE
);
ALTER TABLE lcs_manager_auth.real_job_allowlist ENABLE ROW LEVEL SECURITY;
ALTER TABLE lcs_manager_auth.real_job_allowlist FORCE ROW LEVEL SECURITY;
GRANT SELECT ON lcs_manager_auth.real_job_allowlist TO app_worker;
CREATE POLICY real_jobs_read ON lcs_manager_auth.real_job_allowlist FOR SELECT TO app_worker
 USING(user_id=NULLIF(current_setting('app.user_id',true),'')::uuid);
