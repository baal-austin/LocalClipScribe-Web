"""Completed-only checkpoint repository for trusted upload workers.

A plan hash must bind source, engine, actual model/runtime identity, options
and splitter version. A PCM hash binds the exact chunk bytes. No cache reuse
across jobs. The caller must validate ASR output before saving it.
"""
import json
import re
from dataclasses import dataclass

from app.workers.queue import LeaseLost


@dataclass(frozen=True)
class ChunkKey:
    plan_sha256: str
    ordinal: int
    pcm_sha256: str
    start_frame: int
    frame_count: int

    def __post_init__(self):
        for value in (self.plan_sha256, self.pcm_sha256):
            if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
                raise ValueError("invalid checkpoint hash")
        if type(self.ordinal) is not int or not 0 <= self.ordinal < 48:
            raise ValueError("invalid ordinal")
        if type(self.start_frame) is not int or self.start_frame < 0:
            raise ValueError("invalid start frame")
        if type(self.frame_count) is not int or not 0 < self.frame_count <= 7200 * 16000:
            raise ValueError("invalid frame count")


class ChunkCheckpoints:
    def __init__(self, connect):
        self.connect = connect

    @staticmethod
    def _fence(db, claim):
        row = db.execute("""SELECT id FROM jobs
            WHERE id=%s AND user_id=%s AND source_type='upload'
            AND state='running' AND lease_token=%s
            AND lease_until>clock_timestamp() AND cancel_requested_at IS NULL
            AND deleted_at IS NULL FOR UPDATE""",
            (claim.job_id, claim.user_id, claim.token)).fetchone()
        if row is None:
            raise LeaseLost("checkpoint lease lost")

    @staticmethod
    def _read(db, claim, key):
        row = db.execute("""SELECT pcm_sha256,start_frame,frame_count,result
            FROM job_chunks WHERE job_id=%s AND user_id=%s
            AND plan_sha256=%s AND ordinal=%s""",
            (claim.job_id, claim.user_id, key.plan_sha256, key.ordinal)).fetchone()
        if row is None:
            return None
        if tuple(row[:3]) != (key.pcm_sha256, key.start_frame, key.frame_count):
            raise ValueError("checkpoint identity mismatch")
        return row[3]

    def load(self, claim, key, *, ownership_check=None):
        with self.connect() as db, db.transaction():
            if ownership_check:ownership_check()
            self._fence(db, claim)
            result = self._read(db, claim, key)
            if ownership_check:ownership_check()
            self._fence(db, claim)
            return result

    def save(self, claim, key, result, *, ownership_check=None):
        if not isinstance(result, dict):
            raise ValueError("checkpoint result must be an object")  # noqa: TRY004 -- retain validated public contract
        payload = json.dumps(result, ensure_ascii=False, allow_nan=False)
        if len(payload.encode("utf-8")) > 16 * 1024 * 1024:
            raise ValueError("checkpoint result too large")
        with self.connect() as db, db.transaction():
            if ownership_check:ownership_check()
            self._fence(db, claim)
            existing = self._read(db, claim, key)
            if existing is not None:
                if existing != result:
                    raise ValueError("completed checkpoint cannot be overwritten")
            else:
                db.execute("""INSERT INTO job_chunks
                    (user_id,job_id,plan_sha256,ordinal,pcm_sha256,start_frame,frame_count,result)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
                    (claim.user_id, claim.job_id, key.plan_sha256, key.ordinal,
                     key.pcm_sha256, key.start_frame, key.frame_count, payload))
            if ownership_check:ownership_check()
            self._fence(db, claim)
