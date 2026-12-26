-- GPU admission metadata. Session advisory + inherited OS handle are the authority.
CREATE TABLE gpu_admission (
 resource text PRIMARY KEY,
 owner uuid NOT NULL,
 lock_path text NOT NULL,
 host text NOT NULL,
 backend_pid integer NOT NULL,
 engine text NOT NULL CHECK (engine IN ('whisper','paraformer')),
 valid_until timestamptz NOT NULL
);
REVOKE ALL ON gpu_admission FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON gpu_admission TO app_worker;
