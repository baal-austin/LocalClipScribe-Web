"""Fenced queue for uploaded-media transcription jobs."""
from dataclasses import dataclass
from uuid import UUID, uuid4

from app.core.domain import TranscriptResult
from app.services.transcription.transcript_quality import export_txt, validate_transcript


@dataclass(frozen=True)
class Claim:
    job_id: UUID
    user_id: UUID
    token: UUID
    asset_id: UUID | None = None


class LeaseLost(Exception):
    pass


class Queue:
    def __init__(self, connect):
        self.connect = connect

    def claim(self, source_type='text', *, engine='whisper', ownership_check=None):
        if source_type not in {'text', 'upload'}:
            raise ValueError('unsupported worker source type')
        if engine not in {'whisper', 'paraformer'}:
            raise ValueError('unsupported ASR engine')
        if ownership_check:ownership_check()
        token = uuid4()
        with self.connect() as db, db.transaction():
            row = db.execute("""WITH candidate AS (
              SELECT id FROM jobs WHERE source_type=%s AND state='queued'
                AND (source_type='text' OR (asset_id IS NOT NULL AND asr_engine=%s))
                AND deleted_at IS NULL
                AND available_at<=clock_timestamp() AND cancel_requested_at IS NULL
                AND attempt_count<3 ORDER BY available_at,created_at,id
                FOR UPDATE SKIP LOCKED LIMIT 1)
              UPDATE jobs j SET state='running',lease_token=%s,
                lease_until=clock_timestamp()+interval '60 seconds',
                attempt_count=attempt_count+1,updated_at=now()
              FROM candidate c WHERE j.id=c.id
              RETURNING j.id,j.user_id,j.asset_id""", (source_type, engine, token)).fetchone()
            if ownership_check:ownership_check()
            return Claim(row[0], row[1], token, row[2]) if row else None

    def asset(self, claim):
        with self.connect() as db:
            return db.execute("""SELECT storage_key,size_bytes,sha256,duration_ms
              FROM assets WHERE id=%s AND user_id=%s AND state='ready'
              AND (expires_at IS NULL OR expires_at>now())""",
              (claim.asset_id, claim.user_id)).fetchone()

    def heartbeat(self, claim):
        with self.connect() as db, db.transaction():
            row = db.execute("""UPDATE jobs SET lease_until=clock_timestamp()+interval '60 seconds',
              updated_at=now() WHERE id=%s AND user_id=%s AND lease_token=%s
              AND state='running' AND lease_until>clock_timestamp()
              AND cancel_requested_at IS NULL RETURNING id""",
              (claim.job_id, claim.user_id, claim.token)).fetchone()
            return row is not None

    def cancelled(self, claim):
        with self.connect() as db:
            row = db.execute("""SELECT cancel_requested_at IS NOT NULL OR state<>'running'
              OR lease_token<>%s OR lease_until<=clock_timestamp()
              FROM jobs WHERE id=%s AND user_id=%s""",
              (claim.token, claim.job_id, claim.user_id)).fetchone()
            return row is None or row[0]

    def progress(self, claim, phase, percent=None):
        with self.connect() as db, db.transaction():
            row = db.execute("""UPDATE jobs SET progress=COALESCE(%s,progress),updated_at=now(),
              lease_until=clock_timestamp()+interval '60 seconds'
              WHERE id=%s AND user_id=%s AND lease_token=%s AND state='running'
              AND lease_until>clock_timestamp() AND cancel_requested_at IS NULL RETURNING id""",
              (percent, claim.job_id, claim.user_id, claim.token)).fetchone()
            return row is not None

    def finish_text(self, claim):
        """Complete a manual-text job whose raw document was created at submission."""
        with self.connect() as db, db.transaction():
            # Imported SRT/VTT uses the same tenant policy as raw ASR documents.
            db.execute("SELECT set_config('app.user_id', %s, true)", (str(claim.user_id),))
            row = db.execute("""UPDATE jobs j SET
              state=CASE WHEN cancel_requested_at IS NOT NULL THEN 'cancelled'
                WHEN EXISTS (SELECT 1 FROM documents d WHERE d.job_id=j.id
                  AND d.user_id=j.user_id AND d.kind='raw' AND length(btrim(d.body))>0)
                  THEN 'completed' ELSE 'failed' END,
              progress=CASE WHEN cancel_requested_at IS NULL AND EXISTS
                (SELECT 1 FROM documents d WHERE d.job_id=j.id AND d.user_id=j.user_id
                  AND d.kind='raw' AND length(btrim(d.body))>0) THEN 100 ELSE progress END,
              error_code=CASE WHEN cancel_requested_at IS NULL AND NOT EXISTS
                (SELECT 1 FROM documents d WHERE d.job_id=j.id AND d.user_id=j.user_id
                  AND d.kind='raw' AND length(btrim(d.body))>0) THEN 'RAW_MISSING' END,
              summary_state='skipped',lease_token=NULL,lease_until=NULL,updated_at=now()
              WHERE j.source_type='text' AND j.deleted_at IS NULL AND j.id=%s AND j.user_id=%s AND j.lease_token=%s AND j.state='running'
                AND j.lease_until>clock_timestamp() RETURNING state""",
              (claim.job_id, claim.user_id, claim.token)).fetchone()
            return row[0] if row else None

    def persist_result(self, claim, transcript: TranscriptResult, *, ownership_check=None):
        """Fence raw-document persistence and job completion in one transaction."""
        validate_transcript(transcript)
        if ownership_check:ownership_check()
        with self.connect() as db, db.transaction():
            db.execute("SELECT set_config('app.user_id', %s, true)", (str(claim.user_id),))
            row = db.execute("""SELECT id FROM jobs WHERE id=%s AND user_id=%s
              AND state='running' AND lease_token=%s AND lease_until>clock_timestamp()
              AND cancel_requested_at IS NULL AND deleted_at IS NULL FOR UPDATE""",
              (claim.job_id, claim.user_id, claim.token)).fetchone()
            if row is None:
                return False
            document_id = uuid4()
            saved = db.execute("""INSERT INTO documents
              (id,user_id,job_id,kind,body,language,origin,model_version)
              VALUES (%s,%s,%s,'raw',%s,%s,%s,%s)
              ON CONFLICT (user_id,job_id,kind) DO NOTHING RETURNING id""",
              (document_id, claim.user_id, claim.job_id, export_txt(transcript),
               transcript.language, transcript.origin.value, transcript.model_version)).fetchone()
            if saved is None:
                raise ValueError('raw document already exists')
            if transcript.segments_valid:
                db.cursor().executemany("""INSERT INTO segments
                  (id,user_id,document_id,ordinal,start_ms,end_ms,text,speaker_label)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                  [(uuid4(), claim.user_id, saved[0], s.ordinal, s.start_ms,
                    s.end_ms, s.text, s.speaker) for s in transcript.segments])
            updated = db.execute("""UPDATE jobs SET state='completed',progress=100,error_code=NULL,
              lease_token=NULL,lease_until=NULL,summary_state='skipped',updated_at=now()
              WHERE id=%s AND user_id=%s AND state='running' AND lease_token=%s
              AND lease_until>clock_timestamp() AND cancel_requested_at IS NULL
              RETURNING id""", (claim.job_id, claim.user_id, claim.token)).fetchone()
            if updated is None:
                raise LeaseLost('lease expired during result persistence')
            if ownership_check:ownership_check()
            return True

    def finish(self, claim, error_code=None, *, retryable=False, ownership_check=None):
        with self.connect() as db, db.transaction():
            row = db.execute("""UPDATE jobs j SET
              state=CASE WHEN cancel_requested_at IS NOT NULL THEN 'cancelled'
                WHEN %s::boolean AND attempt_count<3 THEN 'queued' ELSE 'failed' END,
              error_code=CASE WHEN cancel_requested_at IS NOT NULL THEN 'CANCELLED'
                ELSE COALESCE(%s::text, 'RAW_MISSING') END,
              available_at=CASE WHEN %s::boolean AND attempt_count<3
                THEN clock_timestamp()+interval '15 seconds' ELSE available_at END,
              lease_token=NULL,lease_until=NULL,updated_at=now()
              WHERE id=%s AND user_id=%s AND lease_token=%s AND state='running'
              AND lease_until>clock_timestamp() RETURNING state""",
              (retryable, error_code, retryable,
               claim.job_id, claim.user_id, claim.token)).fetchone()
            if ownership_check:ownership_check()
            return row[0] if row else None

    def recover(self):
        with self.connect() as db, db.transaction():
            rows = db.execute("""WITH expired AS (
              SELECT id FROM jobs WHERE state='running' AND source_type IN ('text','upload')
                AND deleted_at IS NULL AND lease_until<=clock_timestamp()
              ORDER BY lease_until,id FOR UPDATE SKIP LOCKED LIMIT 100)
              UPDATE jobs j SET state=CASE WHEN cancel_requested_at IS NOT NULL THEN 'cancelled'
                WHEN attempt_count>=3 THEN 'failed' ELSE 'queued' END,
                error_code=CASE WHEN cancel_requested_at IS NULL AND attempt_count>=3
                  THEN 'LEASE_EXPIRED' END,
                available_at=clock_timestamp()+interval '15 seconds',
                lease_token=NULL,lease_until=NULL,updated_at=now()
              FROM expired e WHERE j.id=e.id RETURNING j.id""").fetchall()
            return len(rows)
