from app.release.ledger import online, queued
from app.services.jobs import JobConflict, JobLimit, JobNotFound, JobRepository


class Unavailable(Exception):
    pass


class Jobs(JobRepository):
    def __init__(self, connect, limits, *, engine="whisper", ready=None):
        super().__init__(connect, active_limit=limits.queued)
        self.limits = limits
        self.engine = engine
        self.ready = ready or (lambda db, selected: selected == engine and online(db, engine))

    def _remaining(self, db, owner):
        # Owner advisory lock serializes admission. Charge on raw document creation,
        # reserve active uploads, and never count failed or cancelled attempts.
        used = db.execute(
            """SELECT COALESCE(sum(a.duration_ms),0) FROM jobs j
               JOIN assets a ON a.user_id=j.user_id AND a.id=j.asset_id
               WHERE j.user_id=%s AND j.source_type='upload' AND (
                 j.state IN ('queued','running') OR (j.state='completed' AND EXISTS (
                   SELECT 1 FROM documents d WHERE d.job_id=j.id AND d.user_id=j.user_id
                     AND d.kind='raw' AND d.created_at>=current_date
                     AND d.created_at<current_date+1)))""",
            (owner,),
        ).fetchone()[0]
        from app.release.user_limits import limits_for
        minutes = limits_for(db,owner,(self.limits.minutes,0,0))[0]
        return max(0, minutes * 60000 - int(used))

    def _quota(self, db):
        owner = db.execute("SELECT current_setting('app.user_id')::uuid").fetchone()[0]
        return {
            "active": queued(db, owner),
            "limit": self.limits.queued,
            "remaining_ms": self._remaining(db, owner),
        }

    def _admit(self, db, owner, asset_id, engine=None):
        super()._admit(db, owner, asset_id)
        if not asset_id:
            return
        if not self.ready(db, engine):
            raise Unavailable()
        duration = db.execute(
            "SELECT duration_ms FROM assets WHERE user_id=%s AND id=%s AND state='ready'",
            (owner, asset_id),
        ).fetchone()
        if not duration or not duration[0]:
            raise JobNotFound()
        if duration[0] > self._remaining(db, owner):
            raise JobLimit()

    def create(
        self,
        user_id,
        source_type,
        source_url,
        source_text,
        title,
        idempotency_key,
        asset_id=None,
        asr_engine=None,
        *, subtitle_format=None, organization=None,
    ):
        if source_type == "upload" and asr_engine is None:
            asr_engine = self.engine
        return super().create(
            user_id,
            source_type,
            source_url,
            source_text,
            title,
            idempotency_key,
            asset_id,
            asr_engine,
            subtitle_format=subtitle_format, organization=organization,
        )

    def soft_delete(self, owner, job):
        with self._db(owner) as db:
            row = db.execute(
                "SELECT state FROM jobs WHERE id=%s AND deleted_at IS NULL FOR UPDATE", (job,)
            ).fetchone()
            if not row:
                raise JobNotFound()
            if (
                row[0] in ("running", "queued")
                or db.execute(
                    """SELECT 1 FROM summary_runs
                  WHERE job_id=%s AND state IN ('queued','running')""",
                    (job,),
                ).fetchone()
            ):
                raise JobConflict()
            db.execute("UPDATE jobs SET deleted_at=now(),updated_at=now() WHERE id=%s", (job,))
