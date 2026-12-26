"""Standalone beta worker. Never imports or launches a GPU worker."""

import asyncio
import logging
import os
import sys
from copy import copy
from pathlib import Path
from time import monotonic
from uuid import uuid4

from app.core.domain import ASROptions, AssetRef
from app.core.execution import ExecutionContext
from app.core.provider_errors import ProviderError
from app.release.config import Limits, Model, connection, media_dir
from app.release.ledger import Ledger, online
from app.services.storage.local import LocalStorage
from app.services.transcription.runtime_identity import canonical_digest, digest_file
from app.services.transcription.subprocess_runner import run_process
from app.services.transcription.whisper import WhisperProvider
from app.workers.checkpoints import ChunkCheckpoints, ChunkKey
from app.workers.queue import Claim, LeaseLost, Queue

log = logging.getLogger(__name__)


def cpu_provider(storage, limits):
    if os.getenv("ASR_MODE", "off") == "off":
        return None
    if (
        os.getenv("ASR_MODE") != "whisper-cpu"
        or not sys.platform.startswith("linux")
        or os.getenv("CPU_REVIEW") != "INDEPENDENT_CPU_APPROVED"
        or os.getenv("LCS_RESOURCE_METRICS")
        or any(Path("/dev").glob("nvidia*"))
        or Path("/dev/dri").exists()
        or Path("/dev/kfd").exists()
    ):
        raise RuntimeError("Requires independently reviewed CPU-only Linux deployment")
    binary = Path("/opt/cpu/whisper-cli")
    model = Path("/opt/cpu/model.bin")
    if not os.access(binary, os.X_OK) or not model.is_file():
        raise RuntimeError("Missing approved CPU bundle")
    identity = [digest_file(f) for f in (binary, model, Path("/usr/bin/ffmpeg"))]
    if identity[:2] != [os.environ["WHISPER_SHA256"], os.environ["MODEL_SHA256"]]:
        raise RuntimeError("CPU bundle mismatch")

    async def run(args, ctx):
        if args[0] == str(binary):
            args = [*args, "--no-gpu"]
        else:
            i = args.index("-i")
            args[i:i] = [
                "-format_whitelist",
                "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,ogg,flac",
            ]
        await run_process(args, ctx, child_env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})

    return WhisperProvider(
        storage,
        executable=str(binary),
        model_path=model,
        ffmpeg="/usr/bin/ffmpeg",
        model_version="whisper-cpu-" + identity[1][:16],
        max_seconds=limits.seconds,
        max_bytes=limits.megabytes * 1024**2,
        runner=run,
        runtime_identity=lambda _: canonical_digest(identity),
    )


class BetaQueue(Queue):
    def __init__(self, connect, limits):
        super().__init__(connect)
        self.limits = limits

    def claim(self, source_type="text", *, engine="whisper", ownership_check=None):
        return self.take(source_type, engine=engine, ownership_check=ownership_check)

    def take(self, kind, *, engine="whisper", ownership_check=None):
        from app.release.compute import current
        with self.connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(780016)")
            device = "gpu" if ownership_check or engine == "paraformer" else "cpu"
            if kind == "upload" and not current().permits(engine, device):
                return None
            token = uuid4()
            row = db.execute(
                """WITH next_job AS (
                SELECT j.id FROM jobs j WHERE j.state='queued' AND j.deleted_at IS NULL
                AND j.source_type=%s AND j.cancel_requested_at IS NULL AND j.attempt_count<3
                AND j.available_at<=clock_timestamp()
                AND (j.source_type='text' OR (j.asr_engine=%s AND j.asset_id IS NOT NULL
                  AND (SELECT count(*) FROM jobs WHERE state='running' AND source_type='upload')<%s))
                AND (SELECT count(*) FROM jobs t WHERE t.user_id=j.user_id AND t.state='running')+
                    (SELECT count(*) FROM summary_runs s WHERE s.user_id=j.user_id AND s.state='running')<%s
                ORDER BY j.available_at,j.created_at,j.id LIMIT 1 FOR UPDATE OF j SKIP LOCKED)
                UPDATE jobs j SET state='running',attempt_count=j.attempt_count+1,
                 lease_token=%s,lease_until=clock_timestamp()+interval '60 seconds',updated_at=now()
                 FROM next_job n WHERE j.id=n.id RETURNING j.id,j.user_id,j.asset_id""",
                (kind, engine, self.limits.parallel, self.limits.running, token),
            ).fetchone()
            if ownership_check:
                ownership_check()
            if row:
                return Claim(row[0], row[1], token, row[2])


async def transcribe(queue, storage, provider, claim):
    points = ChunkCheckpoints(queue.connect)
    next_beat = next_check = 0.0

    def cancelled():
        nonlocal next_beat, next_check
        now = monotonic()
        if now >= next_beat:
            if not queue.heartbeat(claim):
                return True
            next_beat = now + 10
        if now >= next_check:
            next_check = now + 1
            return queue.cancelled(claim)
        return False

    def progress(phase, percent):
        if not queue.progress(claim, phase, percent):
            raise LeaseLost()

    ctx = ExecutionContext(
        claim.user_id,
        claim.job_id,
        claim.token,
        monotonic() + 14400,
        is_cancelled=cancelled,
        on_progress=progress,
        load_chunk=lambda *args: points.load(claim, ChunkKey(*args)),
        on_chunk=lambda *args: points.save(claim, ChunkKey(*args[:-1]), args[-1]),
    )
    try:
        ref = AssetRef(claim.user_id, claim.asset_id)
        asset = queue.asset(claim)
        if not asset or digest_file(storage.path_for(ref, ctx), ctx) != asset[2]:
            queue.finish(claim, "ASSET_INTEGRITY_FAILED")
            return
        provider = copy(provider)
        provider.max_seconds = min(provider.max_seconds, (asset[3] + 999) // 1000 + 1)
        linked = getattr(provider, "linked", None)
        key = linked.key(queue, claim, asset[2]) if linked else None
        cached = linked.get(key) if key else None
        from app.release import catalogue
        engine = getattr(linked, "engine", None)
        if key and engine and not cached:
            cached = catalogue.lookup(key,engine)
        result = cached or await provider.transcribe(ref, ASROptions(), ctx)
        ctx.checkpoint()
        if result.duration_ms and result.duration_ms > asset[3] + 1000:
            raise ValueError("Media exceeds declared duration")
        if not queue.persist_result(claim, result):
            queue.finish(claim, "CANCELLED")
        elif key:
            if not cached:
                linked.save(key, result)
            if engine:
                try:
                    with queue.connect() as db:
                        row = db.execute("SELECT source_url FROM jobs WHERE id=%s AND user_id=%s AND state='completed'",
                                         (claim.job_id,claim.user_id)).fetchone()
                    if row:
                        catalogue.completed(key,engine,result,claim.job_id,row[0])
                except Exception:
                    log.warning("Optional public index unavailable after commit")
    except (LeaseLost, ProviderError) as exc:
        queue.finish(claim, exc.code.value if isinstance(exc, ProviderError) else "LEASE_LOST")
    except (OSError, ValueError):
        log.exception("ASR processing failed")
        queue.finish(claim, "INVALID_MEDIA_OR_RESULT")


def collect(connect, storage):
    with connect() as db:
        rows = db.execute("""UPDATE assets SET state='deleting' WHERE id IN
            (SELECT a.id FROM assets a WHERE a.state IN ('ready','deleting') AND a.expires_at<=now()
               AND NOT EXISTS(SELECT 1 FROM jobs WHERE asset_id=a.id AND state='running')
               ORDER BY a.expires_at LIMIT 50 FOR UPDATE SKIP LOCKED)
            RETURNING id,user_id""").fetchall()
        db.execute("""UPDATE jobs SET state='failed',error_code='MEDIA_EXPIRED',updated_at=now()
            WHERE state='queued' AND asset_id IN (SELECT id FROM assets WHERE expires_at<=now())""")
    for asset, owner in rows:
        ctx = ExecutionContext(owner, uuid4(), uuid4(), float("inf"))
        storage.path_for(AssetRef(owner, asset), ctx).unlink(missing_ok=True)
        with connect() as db:
            db.execute(
                "UPDATE assets SET state='deleted' WHERE id=%s AND state='deleting'", (asset,)
            )


def heartbeat(connect, kind):
    with connect() as db:
        db.execute(
            """INSERT INTO worker_status VALUES(%s,clock_timestamp()+interval '30 seconds')
               ON CONFLICT(kind) DO UPDATE SET valid_until=excluded.valid_until""",
            (kind,),
        )


def expire_waiting(connect, engine, ready, *, only_selected=False):
    """Expire only unclaimed work. Recovery of expired leases belongs to Queue."""
    with connect() as db:
        db.execute(
            """UPDATE jobs SET state='failed',updated_at=clock_timestamp(),
                 error_code=CASE WHEN asr_engine IS DISTINCT FROM %s OR NOT %s
                                 THEN 'ASR_OFFLINE' ELSE 'QUEUE_TIMEOUT' END
               WHERE source_type='upload' AND state='queued' AND deleted_at IS NULL AND
                (NOT %s OR asr_engine=%s) AND
                (available_at < clock_timestamp()-interval '2 hours' OR
                  (available_at < clock_timestamp()-interval '2 minutes'
                   AND (asr_engine IS DISTINCT FROM %s OR NOT %s)))""",
            (engine, ready, only_selected, engine, engine, ready),
        )


async def work(kind):
    connect = connection("app_worker")
    limits = Limits.load()
    queue = BetaQueue(connect, limits)
    model = Model.load() if kind == "summary" else None
    ledger = Ledger(connect, model, limits)
    if kind == "summary" and model and not os.getenv("LLM_API_KEY"):
        raise ValueError("LLM_API_KEY required")
    storage = LocalStorage(media_dir()) if kind != "summary" else None
    provider = cpu_provider(storage, limits) if kind == "asr" else None
    if kind == "asr" and not provider:
        raise RuntimeError("CPU provider disabled")

    async def pulse():
        while True:
            await asyncio.to_thread(
                heartbeat, connect, model.policy if model else kind if not provider else "whisper"
            )
            await asyncio.sleep(8)

    async def loop():
        maintenance = 0
        while True:
            if monotonic() >= maintenance:
                if kind == "text":
                    queue.recover()
                    collect(connect, storage)
                    with connect() as db:
                        ready = online(db, "whisper")
                    expire_waiting(connect, "whisper", ready)
                if kind == "summary":
                    ledger.recover()
                maintenance = monotonic() + 20
            if kind == "summary":
                ticket = ledger.claim()
                if ticket:
                    await ledger.dispatch(ticket)
                    continue
            else:
                claim = queue.take("upload" if provider else "text")
                if claim:
                    if provider:
                        await transcribe(queue, storage, provider, claim)
                    else:
                        queue.finish_text(claim)
                    log.info("Worker cycle complete: %s", kind)
                    continue
            await asyncio.sleep(1)

    await asyncio.gather(pulse(), loop())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if sys.argv[1] not in {"text", "asr", "summary"}:
        raise SystemExit("Expected text, asr or summary")
    asyncio.run(work(sys.argv[1]))
