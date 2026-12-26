"""Tenant-scoped job operations. Every method sets transaction-local RLS context."""
from contextlib import contextmanager
from uuid import UUID, uuid4


class JobNotFound(Exception):
    pass


class JobConflict(Exception):
    pass


class JobLimit(Exception):
    pass


class JobRepository:
    def __init__(self, connection_factory, *, active_limit=None):
        self.active_limit = active_limit
        self.connection_factory = connection_factory

    @contextmanager
    def _db(self, user_id):
        conn = self.connection_factory()
        try:
            with conn.transaction():
                conn.execute("SELECT set_config('app.user_id', %s, true)", (str(user_id),))
                yield conn
        finally:
            conn.close()

    def _quota(self, db):
        count = db.execute("""SELECT count(*) FROM jobs WHERE deleted_at IS NULL
                            AND state IN ('queued','running')""").fetchone()[0]
        return {"active": count, "limit": self.active_limit}

    def quota(self, owner):
        with self._db(owner) as db:
            return self._quota(db)

    def _admit(self, db, owner, asset_id, engine=None):
        if self.active_limit and self._quota(db)["active"] >= self.active_limit:
            raise JobLimit()
        if asset_id and not db.execute(
            """SELECT 1 FROM assets WHERE id=%s AND user_id=%s AND state='ready'
               AND (expires_at IS NULL OR expires_at>clock_timestamp())""",
            (asset_id, owner),
        ).fetchone():
            raise JobNotFound()

    def retry(self, owner, job_id):
        with self._db(owner) as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))
            row = db.execute("""SELECT state,source_type,asset_id,asr_engine FROM jobs
                WHERE id=%s AND deleted_at IS NULL FOR UPDATE""", (job_id,)).fetchone()
            if not row:
                raise JobNotFound()
            if row[0] != "failed" or row[1] == "url" or (row[1] == "upload" and not row[2]):
                raise JobConflict()
            self._admit(db, owner, row[2], row[3])
            db.execute("""UPDATE jobs SET state='queued',progress=0,error_code=NULL,
                cancel_requested_at=NULL,attempt_count=0,available_at=now(),updated_at=now(),
                lease_token=NULL,lease_until=NULL WHERE id=%s""", (job_id,))
            return {"id": str(job_id)}

    def create(self, user_id: UUID, source_type: str, source_url: str | None,
               source_text: str | None, title: str | None, idempotency_key: str | None, asset_id: UUID | None = None,
               asr_engine: str | None = None, *, subtitle_format=None, organization=None):
        if source_type == 'upload':
            asr_engine = asr_engine or 'whisper'
            if asr_engine not in {'whisper', 'paraformer'}:
                raise ValueError('unsupported ASR engine')
        elif asr_engine is not None:
            raise ValueError('ASR engine is only valid for upload jobs')
        job_id = uuid4()
        with self._db(user_id) as db:
            if self.active_limit:
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(user_id),))
                if idempotency_key:
                    existing = db.execute(
                        """SELECT j.id,j.state,j.summary_state,j.source_type,j.source_url,j.title,
                           j.progress,j.error_code,j.created_at,j.updated_at,j.asr_engine,
                           j.asset_id,d.body,j.deleted_at FROM jobs j LEFT JOIN documents d
                           ON d.job_id=j.id AND d.kind='raw' AND d.origin='manual'
                           WHERE j.user_id=%s AND j.idempotency_key=%s""",
                        (user_id, idempotency_key),
                    ).fetchone()
                    if existing:
                        if existing[13] or (existing[3], existing[5], *existing[10:13]) != (
                            source_type, title, asr_engine, asset_id, source_text
                        ):
                            raise JobConflict()
                        return self._serialize(existing[:11])
                self._admit(db, user_id, asset_id, asr_engine)
            row = db.execute(
                """INSERT INTO jobs(id,user_id,source_type,source_url,title,idempotency_key,asset_id,asr_engine)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (user_id,idempotency_key) WHERE idempotency_key IS NOT NULL
                   DO NOTHING RETURNING id,state,summary_state,source_type,source_url,title,
                     progress,error_code,created_at,updated_at,asr_engine""",
                (job_id,user_id,source_type,source_url,title,idempotency_key,asset_id,asr_engine),
            ).fetchone()
            if row is None:
                row = db.execute(
                    """SELECT id,state,summary_state,source_type,source_url,title,progress,
                              error_code,created_at,updated_at,asr_engine FROM jobs
                       WHERE user_id=%s AND idempotency_key=%s AND deleted_at IS NULL""",
                    (user_id,idempotency_key),
                ).fetchone()
            if row is None:
                raise JobConflict("idempotency key conflict")
            if row[0] != job_id and source_type == "upload" and row[-1] != asr_engine:
                raise JobConflict("idempotency key engine mismatch")
            if organization and row[0] == job_id:
                db.execute("UPDATE jobs SET summary_title=%s,auto_policy=%s WHERE id=%s AND user_id=%s",
                           (*organization,job_id,user_id))
            if source_text is not None and row[0] == job_id:
                db.execute(
                    """INSERT INTO documents(id,user_id,job_id,kind,body,origin)
                       VALUES (%s,%s,%s,'raw',%s,%s)""",
                    (uuid4(),user_id,job_id,source_text,"import_"+subtitle_format if subtitle_format else "manual"),
                )
            return self._serialize(row)

    def list(self, user_id: UUID, limit: int = 20, before=None, before_id=None):
        with self._db(user_id) as db:
            cursor = "AND (created_at,id) < (%s,%s)" if before else ""
            args = (user_id,before,before_id or UUID(int=0),limit) if before else (user_id,limit)
            rows = db.execute(
                f"""SELECT id,state,summary_state,source_type,source_url,title,progress,
                           error_code,created_at,updated_at,asr_engine,number
                    FROM (SELECT *,row_number() OVER (ORDER BY created_at,id) AS number
                          FROM jobs WHERE user_id=%s AND deleted_at IS NULL) numbered
                    WHERE deleted_at IS NULL {cursor}
                    ORDER BY created_at DESC,id DESC LIMIT %s""",args
            ).fetchall()
            return [dict(self._serialize(row[:-1]),number=row[-1]) for row in rows]

    def get(self, user_id: UUID, job_id: UUID):
        with self._db(user_id) as db:
            row = db.execute(
                """SELECT id,state,summary_state,source_type,source_url,title,progress,
                          error_code,created_at,updated_at,asr_engine,cancel_requested_at,
                          (SELECT d.id FROM documents d WHERE d.job_id=jobs.id AND d.kind='raw'),
                          (SELECT duration_ms FROM assets WHERE id=jobs.asset_id AND user_id=jobs.user_id)
                   FROM jobs WHERE id=%s AND deleted_at IS NULL""", (job_id,)
            ).fetchone()
            if row is None:
                raise JobNotFound()
            return self._serialize(row)

    def cancel(self, user_id: UUID, job_id: UUID):
        with self._db(user_id) as db:
            row = db.execute(
                """UPDATE jobs SET
                     state=CASE WHEN state='queued' THEN 'cancelled' ELSE state END,
                     cancel_requested_at=CASE WHEN state='running' THEN now()
                                               ELSE cancel_requested_at END,
                     updated_at=now()
                   WHERE id=%s AND deleted_at IS NULL AND state IN ('queued','running')
                   RETURNING id,state,summary_state,source_type,source_url,title,progress,
                     error_code,created_at,updated_at,asr_engine""", (job_id,)
            ).fetchone()
            if row is None:
                exists = db.execute(
                    "SELECT 1 FROM jobs WHERE id=%s AND deleted_at IS NULL", (job_id,)
                ).fetchone()
                if exists:
                    raise JobConflict("job is not cancellable")
                raise JobNotFound()
            return self._serialize(row)

    def soft_delete(self, user_id: UUID, job_id: UUID):
        with self._db(user_id) as db:
            row = db.execute(
                """UPDATE jobs SET deleted_at=now(),updated_at=now()
                   WHERE id=%s AND deleted_at IS NULL AND state NOT IN ('queued','running')
                   RETURNING id""", (job_id,)
            ).fetchone()
            if row is None:
                exists = db.execute(
                    "SELECT state FROM jobs WHERE id=%s AND deleted_at IS NULL", (job_id,)
                ).fetchone()
                if exists:
                    raise JobConflict("cancel or finish the job before deletion")
                raise JobNotFound()

    @staticmethod
    def _serialize(row):
        keys=("id","state","summary_state","source_type","source_url","title","progress",
              "error_code","created_at","updated_at","asr_engine","cancel_requested_at","document_id","duration_ms")
        value=dict(zip(keys,row))
        value["id"]=str(value["id"])
        return value
