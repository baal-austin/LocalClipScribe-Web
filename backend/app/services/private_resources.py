"""Read-only resources using the existing transaction-local tenant boundary."""

from app.services.jobs import JobNotFound, JobRepository
from app.services.results import timeline_count


class PrivateResources(JobRepository):
    def __init__(self, connection_factory, *, completed_only=False):
        super().__init__(connection_factory)
        self.completed_only = completed_only

    document_fields = (
        "document_id",
        "job_id",
        "body",
        "language",
        "origin",
        "model_version",
        "created_at",
        "updated_at",
    )

    def documents(self, owner, limit, offset):
        with self._db(owner) as db:
            rows = db.execute(
                """SELECT d.id,d.job_id,d.body,d.language,d.origin,d.model_version,d.created_at,d.updated_at
                FROM documents d JOIN jobs j ON j.id=d.job_id AND j.user_id=d.user_id
                WHERE d.user_id=%s AND j.deleted_at IS NULL
                AND (NOT %s OR (j.state='completed' AND d.kind='raw')) ORDER BY d.created_at DESC,d.id DESC
                LIMIT %s OFFSET %s""",
                (owner, self.completed_only, limit, offset),
            ).fetchall()
            return [dict(zip(self.document_fields, r)) for r in rows]

    def document(self, owner, document_id):
        with self._db(owner) as db:
            return self._document(db, owner, document_id)

    def _document(self, db, owner, document_id):
        row = db.execute(
            """SELECT d.id,d.job_id,d.body,d.language,d.origin,d.model_version,d.created_at,d.updated_at
            FROM documents d JOIN jobs j ON j.id=d.job_id AND j.user_id=d.user_id
            WHERE d.id=%s AND d.user_id=%s AND j.deleted_at IS NULL
            AND (NOT %s OR (j.state='completed' AND d.kind='raw'))""",
            (document_id, owner, self.completed_only),
        ).fetchone()
        if row is None:
            raise JobNotFound()
        return dict(zip(self.document_fields, row))

    def segments(self, owner, document_id, limit, after):
        with self._db(owner) as db:
            from app.services.results import imported
            from dataclasses import asdict
            doc = self._document(db, owner, document_id)
            track = imported(doc["body"], doc["origin"])
            if track:
                return [asdict(s) for s in track.segments[after+1:after+1+limit]]
            if self.completed_only and not timeline_count(db, owner, document_id):
                return []
            rows = db.execute(
                """SELECT ordinal,start_ms,CASE WHEN end_ms=a.duration_ms+1 THEN a.duration_ms ELSE end_ms END,text,speaker_label FROM segments s
                  LEFT JOIN LATERAL (SELECT a.duration_ms FROM documents d JOIN jobs j ON j.id=d.job_id
                    JOIN assets a ON j.asset_id=a.id WHERE d.id=s.document_id AND d.user_id=s.user_id) a ON true
                WHERE document_id=%s AND user_id=%s AND ordinal>%s ORDER BY ordinal LIMIT %s""",
                (document_id, owner, after, limit),
            ).fetchall()
            return [
                dict(zip(("ordinal", "start_ms", "end_ms", "text", "speaker"), r)) for r in rows
            ]

    def asset(self, owner, asset_id):
        with self._db(owner) as db:
            row = db.execute(
                """SELECT id,original_filename,content_type,size_bytes,sha256,state,expires_at,created_at
                FROM assets WHERE id=%s AND user_id=%s AND state='ready'
                AND (expires_at IS NULL OR expires_at>clock_timestamp())
                AND (NOT %s OR NOT EXISTS (
                       SELECT 1 FROM jobs j WHERE j.user_id=assets.user_id AND j.asset_id=assets.id)
                     OR EXISTS (
                       SELECT 1 FROM jobs j WHERE j.user_id=assets.user_id AND j.asset_id=assets.id
                       AND j.deleted_at IS NULL AND j.state='completed'))""",
                (asset_id, owner, self.completed_only),
            ).fetchone()
            if row is None:
                raise JobNotFound()
            return dict(
                zip(
                    (
                        "asset_id",
                        "original_filename",
                        "content_type",
                        "size_bytes",
                        "sha256",
                        "state",
                        "expires_at",
                        "created_at",
                    ),
                    row,
                )
            )
