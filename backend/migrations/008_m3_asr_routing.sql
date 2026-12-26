-- Preserve historical jobs. Only unfinished legacy uploads need a routing default.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS asr_engine text;
UPDATE jobs SET asr_engine='whisper'
 WHERE source_type='upload' AND state IN ('queued','running') AND asr_engine IS NULL;
ALTER TABLE jobs ADD CONSTRAINT jobs_asr_engine_check CHECK (
 (asr_engine IS NULL OR asr_engine IN ('whisper','paraformer'))
 AND (source_type='upload' OR asr_engine IS NULL)
 AND (source_type<>'upload' OR state NOT IN ('queued','running') OR asr_engine IS NOT NULL)
);
CREATE INDEX ix_jobs_upload_engine_claim ON jobs(asr_engine,available_at,created_at,id)
 WHERE source_type='upload' AND state='queued' AND deleted_at IS NULL;
