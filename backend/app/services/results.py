"""Tenant-scoped reads and downloads of completed jobs."""

import hashlib
import re
from dataclasses import dataclass
from uuid import UUID

from app.core.domain import Segment, TranscriptOrigin, TranscriptResult
from app.services.jobs import JobNotFound, JobRepository
from app.services.transcription.transcript_quality import export_markdown, export_srt, export_txt


def imported(body, origin):
    if origin not in ("import_srt", "import_vtt"):
        return None
    from app.services.sources.subtitle_parser import parse_subtitle
    from app.core.provider_errors import ProviderError
    try:
        result = parse_subtitle(body, origin[7:])
    except ProviderError:
        raise ValueError("invalid subtitle") from None
    if not result.segments or any(s.end_ms <= s.start_ms or s.end_ms > 359999999
                                  for s in result.segments):
        raise ValueError("invalid subtitle timing")
    return result


def filename(title, extension):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]', "_", title or "")
    name = name.strip(" .")[:55].rstrip(" .") or "LocalClipScribe"
    if re.match(r"(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\s*\.|$)", name):
        name = "_" + name
    return f"{name}.{extension}"


@dataclass(frozen=True)
class Source:
    doc: UUID
    revision: int
    body: str
    title: str
    source_type: str
    origin: str
    duration: int | None
    summary_state: str
    stamp: str
    expired: bool
    cues: tuple = ()

    @property
    def fingerprint(self):
        return hashlib.sha256(f"{self.doc}:{self.revision}:{self.body}".encode()).hexdigest()

    @property
    def media(self):
        return self.source_type == "upload" and self.origin in ("asr", "subtitle")


def source(db, owner, job, *, lock=False):
    row = db.execute(
        """SELECT d.id,d.revision,d.body,j.title,j.source_type,d.origin,a.duration_ms,
                  j.summary_state,j.updated_at,
                  j.updated_at < clock_timestamp()-interval '60 seconds'
           FROM jobs j JOIN documents d ON j.id=d.job_id AND j.user_id=d.user_id
           LEFT JOIN assets a ON j.asset_id=a.id AND a.user_id=j.user_id
           WHERE j.id=%s AND j.user_id=%s AND j.deleted_at IS NULL
             AND j.state='completed' AND d.kind='raw'"""
        + (" FOR UPDATE OF j" if lock else ""),
        (job, owner),
    ).fetchone()
    if not row:
        raise JobNotFound()
    track = imported(row[2], row[5])
    if track:
        return Source(row[0], row[1], track.text, row[3], row[4], "subtitle",
                      None, row[7], row[8].isoformat(), row[9], track.segments)
    return Source(*row[:8], row[8].isoformat(), row[9])


def timeline_count(db, owner, doc):
    # Check the whole sequence before advertising a paged timeline.
    row = db.execute(
        """SELECT count(*),bool_and(ordinal=expected AND start_ms>=prev AND end_ms>start_ms
                    AND (duration_ms IS NULL OR (start_ms<duration_ms AND end_ms<=duration_ms+1))
                    AND text ~ '[^[:space:]]'
                    AND (speaker_label IS NULL OR (length(speaker_label)<=128
                         AND speaker_label !~ '[[:cntrl:]]')))
           FROM (SELECT s.*,a.duration_ms,row_number() OVER w - 1 AS expected,
                   lag(s.start_ms,1,0::bigint) OVER w AS prev
                 FROM segments s JOIN documents d ON s.document_id=d.id AND s.user_id=d.user_id
                 JOIN jobs j ON j.id=d.job_id AND j.user_id=d.user_id
                 LEFT JOIN assets a ON a.id=j.asset_id AND a.user_id=j.user_id
                 WHERE d.id=%s AND d.user_id=%s AND d.kind='raw' AND d.origin IN ('asr','subtitle')
                    AND j.source_type='upload' AND j.state='completed' AND j.deleted_at IS NULL
                 WINDOW w AS (ORDER BY s.ordinal)) chain""",
        (doc, owner),
    ).fetchone()
    return row[0] if row[1] else 0


class Results(JobRepository):
    def read(self, owner, job):
        with self._db(owner) as db:
            raw = source(db, owner, job)
            count = len(raw.cues) or (timeline_count(db, owner, raw.doc) if raw.media else 0)
            return {
                "body": raw.body,
                "document_id": raw.doc,
                "version": raw.fingerprint,
                "revision": raw.revision,
                "segments": count,
            }

    def export(self, owner, job, fmt):
        with self._db(owner) as db:
            raw = source(db, owner, job)
            origin = TranscriptOrigin(raw.origin) if raw.media or raw.cues else TranscriptOrigin.MANUAL
            segments = raw.cues
            if fmt == "srt" and not segments:
                if not raw.media:
                    raise ValueError("missing timeline")
                rows = db.execute(
                    """SELECT ordinal,start_ms,end_ms,text,speaker_label FROM segments
                    WHERE document_id=%s AND user_id=%s ORDER BY ordinal""",
                    (raw.doc, owner),
                )
                # ffprobe container and decoded PCM durations can round 1 ms apart.
                segments = tuple(Segment(i,start,raw.duration if raw.duration and end==raw.duration+1 else end,text,speaker)
                                 for i,start,end,text,speaker in rows)
            result = TranscriptResult(
                raw.body,
                origin,
                duration_ms=raw.duration if raw.media else None,
                segments=segments,
                segments_valid=bool(segments),
            )
            name = filename(raw.title, fmt)
            if fmt == "srt":
                return name, export_srt(result)
            if fmt == "txt":
                return name, export_txt(result)
            return name, export_markdown(result, title=name[:-3])
