"""PostgreSQL persistence boundary. Pass a psycopg3 connection factory."""
from contextlib import contextmanager
from uuid import UUID, uuid4
from typing import Protocol

from app.core.domain import TranscriptResult
from app.services.transcription.transcript_quality import export_txt, validate_transcript


class OrganizedTranscript(Protocol):
    """Summary fields required by persistence, independent of the AI implementation."""

    summary: str
    model_version: str
    source_fingerprint: str
    usage_input_tokens: int | None
    usage_output_tokens: int | None


class RevisionConflict(Exception):
    """The caller's optimistic-lock revision is stale."""


class PostgresTranscriptRepository:
    def __init__(self, connection_factory):
        self.connection_factory = connection_factory

    @contextmanager
    def _connection(self, user_id: UUID):
        connection = self.connection_factory()
        try:
            with connection.transaction():
                connection.execute(
                    "SELECT set_config('app.user_id', %s, true)", (str(user_id),)
                )
                yield connection
        finally:
            connection.close()

    def save_raw(self, *, user_id: UUID, job_id: UUID, transcript: TranscriptResult) -> UUID:
        """Insert immutable raw text once; a retry returns the existing document."""
        validate_transcript(transcript)
        document_id = uuid4()
        with self._connection(user_id) as connection:
            cursor = connection.execute(
                """INSERT INTO documents
                   (id,user_id,job_id,kind,body,language,origin,model_version)
                   VALUES (%s,%s,%s,'raw',%s,%s,%s,%s)
                   ON CONFLICT (user_id,job_id,kind) DO NOTHING
                   RETURNING id""",
                (document_id, user_id, job_id, export_txt(transcript),
                 transcript.language, transcript.origin.value, transcript.model_version),
            )
            row = cursor.fetchone()
            if row is None:
                cursor = connection.execute(
                    "SELECT id FROM documents WHERE user_id=%s AND job_id=%s AND kind='raw'",
                    (user_id, job_id),
                )
                row = cursor.fetchone()
                if row is None:
                    raise LookupError("job not found or raw document unavailable")
                return row[0]
            saved_id = row[0]
            if transcript.segments_valid:
                connection.executemany(
                    """INSERT INTO segments
                       (id,user_id,document_id,ordinal,start_ms,end_ms,text,speaker_label)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                    [(uuid4(), user_id, saved_id, s.ordinal, s.start_ms,
                      s.end_ms, s.text, s.speaker) for s in transcript.segments],
                )
            return saved_id

    def save_summary(self, *, user_id: UUID, job_id: UUID,
                     summary: OrganizedTranscript, expected_revision: int | None = None) -> UUID:
        document_id = uuid4()
        with self._connection(user_id) as connection:
            cursor = connection.execute(
                """INSERT INTO documents
                   (id,user_id,job_id,kind,body,model_version,source_fingerprint,
                    usage_input_tokens,usage_output_tokens)
                   SELECT %s,%s,%s,'summary',%s,%s,%s,%s,%s
                   WHERE EXISTS (SELECT 1 FROM jobs
                     WHERE id=%s AND user_id=%s AND deleted_at IS NULL)
                   ON CONFLICT (user_id,job_id,kind) DO UPDATE SET
                     body=EXCLUDED.body, model_version=EXCLUDED.model_version,
                     source_fingerprint=EXCLUDED.source_fingerprint,
                     usage_input_tokens=EXCLUDED.usage_input_tokens,
                     usage_output_tokens=EXCLUDED.usage_output_tokens,
                     revision=documents.revision+1, updated_at=now()
                   RETURNING id, revision""",
                (document_id, user_id, job_id, summary.summary, summary.model_version,
                 summary.source_fingerprint, summary.usage_input_tokens,
                 summary.usage_output_tokens, job_id, user_id),
            )
            row = cursor.fetchone()
            if row is None:
                raise LookupError("job not found or deleted")
            saved_id, revision = row
            if expected_revision is not None and revision != expected_revision + 1:
                raise RevisionConflict("summary revision changed")
            return saved_id

    def update_document(self, *, user_id: UUID, document_id: UUID,
                        body: str, expected_revision: int) -> int:
        if not body.strip() or type(expected_revision) is not int or expected_revision < 1:
            raise ValueError("body and positive revision required")
        with self._connection(user_id) as connection:
            cursor = connection.execute(
                """UPDATE documents SET body=%s, revision=revision+1, updated_at=now()
                   WHERE id=%s AND user_id=%s AND revision=%s
                   RETURNING revision""",
                (body, document_id, user_id, expected_revision),
            )
            row = cursor.fetchone()
            if row is None:
                raise RevisionConflict("document missing or revision stale")
            return row[0]
