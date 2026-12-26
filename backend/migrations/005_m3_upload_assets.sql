-- M3-06 private uploaded media assets. Object bytes remain outside PostgreSQL.
CREATE TABLE IF NOT EXISTS assets (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    storage_key text NOT NULL UNIQUE,
    original_filename text NOT NULL,
    content_type text NOT NULL,
    size_bytes bigint NOT NULL CHECK (size_bytes > 0),
    sha256 char(64) NOT NULL,
    state text NOT NULL DEFAULT 'ready' CHECK (state IN ('ready','deleting','deleted')),
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id,id)
);
ALTER TABLE assets ENABLE ROW LEVEL SECURITY;
ALTER TABLE assets FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_assets ON assets USING (
  user_id = NULLIF(current_setting('app.user_id', true), '')::uuid
) WITH CHECK (
  user_id = NULLIF(current_setting('app.user_id', true), '')::uuid
);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS asset_id uuid;
ALTER TABLE jobs ADD CONSTRAINT jobs_asset_owner_fk
 FOREIGN KEY (user_id,asset_id) REFERENCES assets(user_id,id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_assets_expiry ON assets(expires_at) WHERE expires_at IS NOT NULL;
