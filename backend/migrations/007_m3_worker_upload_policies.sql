-- app_worker is provisioned separately and must remain NOSUPERUSER NOBYPASSRLS.
GRANT SELECT ON assets TO app_worker;
GRANT INSERT ON documents, segments TO app_worker;

-- Trusted worker-only policies for upload jobs and their raw transcripts.
CREATE POLICY worker_upload_jobs_select ON jobs FOR SELECT TO app_worker
 USING (source_type='upload' AND deleted_at IS NULL);
CREATE POLICY worker_upload_jobs_update ON jobs FOR UPDATE TO app_worker
 USING (source_type='upload' AND deleted_at IS NULL)
 WITH CHECK (source_type='upload' AND deleted_at IS NULL);
CREATE POLICY worker_assets_select ON assets FOR SELECT TO app_worker USING (state='ready');
CREATE POLICY worker_documents_select ON documents FOR SELECT TO app_worker
 USING (kind='raw' AND EXISTS (SELECT 1 FROM jobs j WHERE j.id=job_id
   AND j.user_id=documents.user_id AND j.source_type='upload' AND j.deleted_at IS NULL));
CREATE POLICY worker_documents_insert ON documents FOR INSERT TO app_worker
 WITH CHECK (kind='raw' AND EXISTS (SELECT 1 FROM jobs j WHERE j.id=job_id
   AND j.user_id=documents.user_id AND j.source_type='upload' AND j.deleted_at IS NULL));
CREATE POLICY worker_segments_insert ON segments FOR INSERT TO app_worker
 WITH CHECK (EXISTS (SELECT 1 FROM documents d JOIN jobs j
   ON j.id=d.job_id AND j.user_id=d.user_id WHERE d.id=document_id
   AND d.user_id=segments.user_id AND d.kind='raw' AND j.source_type='upload'
   AND j.deleted_at IS NULL));
