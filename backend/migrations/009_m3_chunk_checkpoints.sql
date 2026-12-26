-- Internal completed chunk checkpoints. No web runtime access.
CREATE TABLE job_chunks (
  user_id uuid NOT NULL,
  job_id uuid NOT NULL,
  plan_sha256 text NOT NULL CHECK (plan_sha256 ~ '^[0-9a-f]{64}$'),
  ordinal integer NOT NULL CHECK (ordinal BETWEEN 0 AND 47),
  pcm_sha256 text NOT NULL CHECK (pcm_sha256 ~ '^[0-9a-f]{64}$'),
  start_frame bigint NOT NULL CHECK (start_frame >= 0),
  frame_count bigint NOT NULL CHECK (frame_count > 0),
  result jsonb NOT NULL CHECK (jsonb_typeof(result) = 'object'
    AND octet_length(result::text) <= 16777216),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (job_id, plan_sha256, ordinal),
  FOREIGN KEY (user_id,job_id) REFERENCES jobs(user_id,id) ON DELETE CASCADE
);
ALTER TABLE job_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_chunks FORCE ROW LEVEL SECURITY;
GRANT SELECT, INSERT ON job_chunks TO app_worker;
CREATE POLICY worker_chunk_read ON job_chunks FOR SELECT TO app_worker
 USING (EXISTS (SELECT 1 FROM jobs j WHERE j.id=job_chunks.job_id
   AND j.user_id=job_chunks.user_id AND j.source_type='upload'
   AND j.state='running' AND j.deleted_at IS NULL));
CREATE POLICY worker_chunk_insert ON job_chunks FOR INSERT TO app_worker
 WITH CHECK (EXISTS (SELECT 1 FROM jobs j WHERE j.id=job_chunks.job_id
   AND j.user_id=job_chunks.user_id AND j.source_type='upload'
   AND j.state='running' AND j.deleted_at IS NULL
   AND j.cancel_requested_at IS NULL AND j.lease_until>clock_timestamp()));
