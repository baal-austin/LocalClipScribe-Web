-- M2-09 persistence foundation. Requires the application's users table.
-- Apply with a migration owner; runtime role must be NOSUPERUSER NOBYPASSRLS.
CREATE TABLE IF NOT EXISTS jobs (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued','running','completed','failed','cancelled')),
    summary_state text NOT NULL DEFAULT 'pending'
        CHECK (summary_state IN ('pending','running','completed','failed','skipped')),
    deleted_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, id)
);
CREATE TABLE IF NOT EXISTS documents (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    job_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('raw','corrected','summary')),
    body text NOT NULL CHECK (length(body) > 0),
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    language text,
    origin text,
    model_version text,
    source_fingerprint char(64),
    usage_input_tokens bigint CHECK (usage_input_tokens IS NULL OR usage_input_tokens >= 0),
    usage_output_tokens bigint CHECK (usage_output_tokens IS NULL OR usage_output_tokens >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (user_id, job_id) REFERENCES jobs(user_id, id) ON DELETE CASCADE,
    UNIQUE (user_id, job_id, kind),
    UNIQUE (user_id, id)
);
CREATE TABLE IF NOT EXISTS segments (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL,
    document_id uuid NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    start_ms bigint NOT NULL CHECK (start_ms >= 0),
    end_ms bigint NOT NULL CHECK (end_ms > start_ms),
    text text NOT NULL CHECK (length(btrim(text)) > 0),
    speaker_label text,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (user_id, document_id) REFERENCES documents(user_id, id) ON DELETE CASCADE,
    UNIQUE (user_id, document_id, ordinal)
);
CREATE INDEX IF NOT EXISTS ix_jobs_user_created ON jobs(user_id, created_at DESC) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_documents_job_kind ON documents(user_id, job_id, kind);
CREATE INDEX IF NOT EXISTS ix_segments_document_ordinal ON segments(user_id, document_id, ordinal);
ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE segments ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;
ALTER TABLE documents FORCE ROW LEVEL SECURITY;
ALTER TABLE segments FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_jobs ON jobs;
CREATE POLICY tenant_jobs ON jobs USING (
  user_id = NULLIF(current_setting('app.user_id', true), '')::uuid
) WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);
DROP POLICY IF EXISTS tenant_documents ON documents;
CREATE POLICY tenant_documents ON documents USING (
  user_id = NULLIF(current_setting('app.user_id', true), '')::uuid
) WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);
DROP POLICY IF EXISTS tenant_segments ON segments;
CREATE POLICY tenant_segments ON segments USING (
  user_id = NULLIF(current_setting('app.user_id', true), '')::uuid
) WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);
