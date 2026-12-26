-- M3-06-02 validated media metadata. Uploads are probed before an asset is published.
ALTER TABLE assets ADD COLUMN IF NOT EXISTS duration_ms integer
    CHECK (duration_ms IS NULL OR duration_ms > 0);
ALTER TABLE assets ADD COLUMN IF NOT EXISTS format_name varchar(128);
ALTER TABLE assets ADD COLUMN IF NOT EXISTS audio_codec varchar(64);
ALTER TABLE assets ADD COLUMN IF NOT EXISTS video_codec varchar(64);
ALTER TABLE assets ADD COLUMN IF NOT EXISTS width integer
    CHECK (width IS NULL OR width > 0);
ALTER TABLE assets ADD COLUMN IF NOT EXISTS height integer
    CHECK (height IS NULL OR height > 0);
ALTER TABLE assets ADD COLUMN IF NOT EXISTS sample_rate integer
    CHECK (sample_rate IS NULL OR sample_rate > 0);
ALTER TABLE assets ADD COLUMN IF NOT EXISTS channels smallint
    CHECK (channels IS NULL OR channels > 0);
