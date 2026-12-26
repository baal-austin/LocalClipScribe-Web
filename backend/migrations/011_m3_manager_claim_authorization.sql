-- Apply once in one administrator transaction, after backup. No historical edits.
CREATE ROLE lcs_manager_reader NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
CREATE ROLE lcs_manager_verifier_owner NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
CREATE SCHEMA lcs_manager_auth;
REVOKE ALL ON SCHEMA lcs_manager_auth FROM PUBLIC;
DO $guard$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_namespace n,
      LATERAL pg_catalog.aclexplode(COALESCE(n.nspacl,pg_catalog.acldefault('n',n.nspowner))) a
      WHERE n.nspname='public' AND a.grantee=0 AND a.privilege_type='CREATE') THEN
    RAISE EXCEPTION 'public schema CREATE must be reviewed before Manager provisioning';
  END IF;
  EXECUTE pg_catalog.format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC',pg_catalog.current_database());
  EXECUTE pg_catalog.format('GRANT TEMPORARY ON DATABASE %I TO app_runtime, app_worker',pg_catalog.current_database());
END $guard$;

CREATE TABLE lcs_manager_auth.claim_bindings (
  job_id uuid NOT NULL REFERENCES public.jobs(id) ON DELETE CASCADE,
  user_id uuid NOT NULL,
  claim_token uuid NOT NULL,
  claim_generation integer NOT NULL CHECK (claim_generation > 0),
  plan_sha256 text NOT NULL CHECK (plan_sha256 ~ '^[0-9a-f]{64}$'),
  engine text NOT NULL CHECK (engine='paraformer'),
  worker_sid text NOT NULL CHECK (length(worker_sid)<=184 AND worker_sid ~ '^S-1-[0-9]+(-[0-9]+){1,15}$'),
  worker_instance_id uuid NOT NULL,
  manager_generation uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(job_id,claim_token),
  FOREIGN KEY(user_id,job_id) REFERENCES public.jobs(user_id,id)
);
ALTER TABLE lcs_manager_auth.claim_bindings ENABLE ROW LEVEL SECURITY;
ALTER TABLE lcs_manager_auth.claim_bindings FORCE ROW LEVEL SECURITY;
GRANT USAGE ON SCHEMA lcs_manager_auth TO app_worker,lcs_manager_reader,lcs_manager_verifier_owner;
GRANT USAGE ON SCHEMA public TO lcs_manager_verifier_owner;
GRANT SELECT,INSERT ON lcs_manager_auth.claim_bindings TO app_worker;
GRANT SELECT ON lcs_manager_auth.claim_bindings TO lcs_manager_verifier_owner;
GRANT SELECT(id,user_id,lease_token,attempt_count,state,source_type,asr_engine,lease_until,
             cancel_requested_at,deleted_at) ON public.jobs TO lcs_manager_verifier_owner;
CREATE POLICY binding_read ON lcs_manager_auth.claim_bindings FOR SELECT
 TO app_worker,lcs_manager_verifier_owner
 USING(user_id=NULLIF(current_setting('app.user_id',true),'')::uuid);
CREATE POLICY binding_insert ON lcs_manager_auth.claim_bindings FOR INSERT TO app_worker
 WITH CHECK(user_id=NULLIF(current_setting('app.user_id',true),'')::uuid AND EXISTS (
   SELECT 1 FROM public.jobs j WHERE j.id=job_id AND j.user_id=claim_bindings.user_id
    AND j.lease_token=claim_token AND j.attempt_count=claim_generation
    AND j.asr_engine=engine AND j.source_type='upload' AND j.state='running'
    AND j.lease_until>clock_timestamp() AND j.deleted_at IS NULL AND j.cancel_requested_at IS NULL));

CREATE FUNCTION lcs_manager_auth.verify_claim(
 p_user uuid,p_job uuid,p_token uuid,p_plan text,p_generation integer,p_engine text,
 p_sid text,p_worker uuid,p_manager uuid) RETURNS boolean
 LANGUAGE plpgsql SECURITY DEFINER
 SET search_path=pg_catalog,pg_temp SET row_security=on SET app.user_id=''
AS $verify$
BEGIN
 IF p_user IS NULL OR p_job IS NULL OR p_token IS NULL OR p_worker IS NULL OR p_manager IS NULL
    OR p_user='00000000-0000-0000-0000-000000000000'::uuid
    OR p_job='00000000-0000-0000-0000-000000000000'::uuid
    OR p_token='00000000-0000-0000-0000-000000000000'::uuid
    OR p_worker='00000000-0000-0000-0000-000000000000'::uuid
    OR p_manager='00000000-0000-0000-0000-000000000000'::uuid
    OR p_plan IS NULL OR length(p_plan)<>64 OR p_plan !~ '^[0-9a-f]{64}$'
    OR p_generation IS NULL OR p_generation<1 OR p_engine IS DISTINCT FROM 'paraformer'
    OR p_sid IS NULL OR length(p_sid)>184 OR p_sid !~ '^S-1-[0-9]+(-[0-9]+){1,15}$' THEN
   RETURN false;
 END IF;
 PERFORM pg_catalog.set_config('app.user_id',p_user::text,true);
 RETURN EXISTS(SELECT 1 FROM public.jobs j JOIN lcs_manager_auth.claim_bindings b
    ON b.job_id=j.id AND b.user_id=j.user_id AND b.claim_token=j.lease_token
  WHERE j.id=p_job AND j.user_id=p_user AND j.lease_token=p_token
   AND j.state='running' AND j.source_type='upload' AND j.asr_engine=p_engine
   AND j.lease_until>pg_catalog.clock_timestamp()
   AND j.cancel_requested_at IS NULL AND j.deleted_at IS NULL
   AND j.attempt_count=p_generation AND b.claim_generation=p_generation
   AND b.plan_sha256=p_plan AND b.engine=p_engine AND b.worker_sid=p_sid
   AND b.worker_instance_id=p_worker AND b.manager_generation=p_manager);
END $verify$;
REVOKE ALL ON FUNCTION lcs_manager_auth.verify_claim(uuid,uuid,uuid,text,integer,text,text,uuid,uuid) FROM PUBLIC;
-- Target ownership requires CREATE during transfer; remove it in this transaction.
GRANT CREATE ON SCHEMA lcs_manager_auth TO lcs_manager_verifier_owner;
ALTER FUNCTION lcs_manager_auth.verify_claim(uuid,uuid,uuid,text,integer,text,text,uuid,uuid)
 OWNER TO lcs_manager_verifier_owner;
REVOKE CREATE ON SCHEMA lcs_manager_auth FROM lcs_manager_verifier_owner;
GRANT EXECUTE ON FUNCTION lcs_manager_auth.verify_claim(uuid,uuid,uuid,text,integer,text,text,uuid,uuid)
 TO lcs_manager_reader;
