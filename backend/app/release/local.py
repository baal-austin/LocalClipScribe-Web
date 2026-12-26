"""Loopback V1. Only the task Worker can announce a verified GPU session."""

import asyncio
import logging
import os
import shutil
import socket
from pathlib import Path
from time import monotonic

import psycopg

from app.release import compute
from app.release.config import Limits, Model
from app.release.jobs import Unavailable
from app.release.ledger import Ledger, online
from app.release.worker import BetaQueue, expire_waiting, heartbeat
from app.services.jobs import JobConflict, JobNotFound, JobRepository
from app.services.summaries import MODEL as SIMULATION_MODEL
from app.services.summaries import Summaries
from app.workers.queue import Queue

# A live PG session lock makes a stale heartbeat unusable on process exit.
GPU_SESSION = 780017
MAINTENANCE = "local-queue"
GPU = "gpu:paraformer"


def local_model():
    try:
        if os.getenv("LLM_MODE") == "local":
            from app.release.qwen import load

            return load()
        model = Model.load()
        if model and not os.getenv("LLM_API_KEY", "").strip():
            raise ValueError("Missing provider key")
        return model
    except (KeyError, ValueError, OSError):
        logging.getLogger(__name__).warning("Summaries disabled: check provider settings")
        return None


class OfflineJobs(JobRepository):
    """Old preview schema remains readable. Never enqueue unserviceable uploads."""

    def _admit(self, db, owner, asset_id, engine=None):
        super()._admit(db, owner, asset_id, engine)
        if asset_id:
            raise Unavailable()


class LocalLedger(Ledger):
    """Pre-upgrade simulation documents remain readable and clearly labelled."""

    def rename(self,owner,job,title):
        with self._db(owner) as db:
            if not db.execute("""UPDATE jobs SET summary_title=%s WHERE id=%s AND user_id=%s
                AND deleted_at IS NULL AND state='completed' RETURNING id""",(title,job,owner)).fetchone():
                raise JobNotFound()
        return {"title":title}

    def automatic(self,connect):
        from app.services.summaries import Generate, TooLong
        from app.services.jobs import JobLimit
        if not self.model or not self.model.local:
            return
        with connect() as db:
            rows=db.execute("""SELECT user_id,id,auto_policy FROM jobs WHERE auto_policy IS NOT NULL
                AND state='completed' AND deleted_at IS NULL ORDER BY created_at LIMIT 20""").fetchall()
        for owner,job,policy in rows:
            error=None
            try:
                status=self.status(owner,job)
                if not status.get("run"):
                    if policy!=self.model.policy:
                        error="policy_changed"
                    elif not status.get("available"):
                        continue
                    else:
                        self.start(owner,job,Generate(version=status["version"],policy=policy,consent=True))
            except (JobNotFound,JobConflict):
                continue
            except (JobLimit,TooLong) as exc:
                error=type(exc).__name__
            with self._db(owner) as db:
                db.execute("UPDATE jobs SET auto_policy=NULL,auto_error=%s WHERE id=%s AND user_id=%s AND auto_policy=%s",
                           (error,job,owner,policy))

    def archived(self, owner, job):
        with self._db(owner) as db:
            return bool(
                db.execute(
                    """SELECT 1 FROM documents WHERE job_id=%s AND user_id=%s
                    AND kind='summary' AND model_version=%s""",
                    (job, owner, SIMULATION_MODEL),
                ).fetchone()
            )

    def status(self, owner, job):
        if self.archived(owner, job):
            return Summaries(self.connection_factory).status(owner, job)
        value=super().status(owner,job)
        with self._db(owner) as db:
            title,policy,error=db.execute("SELECT summary_title,auto_policy,auto_error FROM jobs WHERE id=%s AND user_id=%s",(job,owner)).fetchone()
            if self.model and self.model.local and not enabled(db, "qwen"):
                value["available"] = False
        return dict(value,heading=title,automatic=bool(policy),auto_error=error)

    def export(self, owner, job):
        if self.archived(owner, job):
            return Summaries(self.connection_factory).export(owner, job)
        name,body=super().export(owner,job)
        with self._db(owner) as db:
            title=db.execute("SELECT summary_title FROM jobs WHERE id=%s AND user_id=%s",(job,owner)).fetchone()[0]
        return name,(title+"\n\n"+body if title else body)

    def start(self, owner, job, request):
        if self.archived(owner, job):
            raise JobConflict()
        if self.model and self.model.local:
            with self._db(owner) as db:
                if not enabled(db, "qwen"):
                    raise JobConflict()
        return super().start(owner, job, request)


def asr_online(db, marker=GPU):
    return (
        online(db, MAINTENANCE)
        and online(db, marker)
        and bool(
            db.execute(
                """SELECT 1 FROM pg_locks l JOIN pg_stat_activity a USING(pid)
               WHERE a.datname=current_database() AND a.usename='v1_worker'
               AND l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
               AND l.locktype='advisory' AND l.granted AND l.mode='ExclusiveLock'
               AND l.classid=0 AND l.objid=%s AND l.objsubid=1""",
                (GPU_SESSION,),
            ).fetchone()
        )
    )


def enabled(db, engine):
    mode = compute.current().mode(engine)
    if mode == "gpu":
        return asr_online(db, GPU if engine == "paraformer" else "gpu:fit:" + engine)
    return mode != "off"


def cpu_online(db):
    return online(db, MAINTENANCE) and online(db, "local-whisper")


def maintain(connect, cpu=False):
    Queue(connect).recover()
    with connect() as db:
        whisper = cpu and cpu_online(db) and enabled(db, "whisper")
        paraformer = enabled(db, "paraformer")
    expire_waiting(connect, "whisper", whisper, only_selected=True)
    expire_waiting(connect, "paraformer", paraformer, only_selected=True)


def prefer_gpu(connect, engine):
    policy = compute.current()
    if policy.mode(engine) != "auto":
        return not policy.permits(engine, "cpu")
    marker = "gpu:fit:" if policy.priority == "prefer" else "gpu:auto:"
    with connect() as db:
        return asr_online(db, marker + engine)


async def services(connect, limits, model, stopped, cpu=False, automatic=None):
    """Separate from GPU control. No automatic deletion of historical assets."""
    ledger = Ledger(connect, model, limits)

    async def watch():
        while not stopped():
            try:
                await asyncio.to_thread(maintain, connect, cpu)
                await asyncio.to_thread(heartbeat, connect, MAINTENANCE)
            except (psycopg.Error, OSError, ValueError, JobNotFound, JobConflict):
                logging.getLogger(__name__).error("Queue maintenance failed")
            try:
                await asyncio.to_thread(ledger.recover)
                if model:
                    await asyncio.to_thread(heartbeat, connect, model.policy)
                    if automatic and model.local:
                        await asyncio.to_thread(automatic.automatic, connect)
            except (psycopg.Error, OSError, ValueError, JobNotFound, JobConflict):
                logging.getLogger(__name__).error("Summary recovery failed")
            await asyncio.sleep(6)

    async def summaries():
        while model and not stopped():
            try:
                if model.local and await asyncio.to_thread(prefer_gpu, connect, "qwen"):
                    await asyncio.sleep(1)
                    continue
                ticket = await asyncio.to_thread(ledger.claim, local_device="cpu" if model.local else None)
                if ticket:
                    await ledger.dispatch(ticket)
                    continue
            except (psycopg.Error, OSError, ValueError, JobNotFound, JobConflict):
                # Dispatched runs remain fenced. Recovery reconciles uncertain costs.
                logging.getLogger(__name__).error("Summary dispatch failed")
                await asyncio.sleep(5)
            await asyncio.sleep(1)

    await asyncio.gather(watch(), summaries())


ROUTES = [GPU, "gpu:multi", "gpu:auto:whisper", "gpu:auto:qwen",
          "gpu:fit:whisper", "gpu:fit:qwen", "gpu:standby"]


class LiveGPU:
    """Publish only after the registered authority and D2-A manifest both pass."""

    def __init__(self, db):
        self.db = db
        self.multi = False
        self.routes = frozenset({GPU})
        self.next = 0
        if not db.execute("SELECT pg_try_advisory_lock(%s)", (GPU_SESSION,)).fetchone()[0]:
            raise RuntimeError("Another local GPU Worker is connected")
        self.offline()

    def route(self, allowed, busy=None):
        routes = {"gpu:multi"} if allowed else {"gpu:standby"}
        if "paraformer" in allowed:
            routes.add(GPU)
        for engine in ("whisper", "qwen"):
            if engine in allowed:
                routes.add("gpu:fit:" + engine)
            if engine in allowed and (not busy or busy == engine):
                routes.add("gpu:auto:" + engine)
        if routes != self.routes:
            self.routes = frozenset(routes)
            self.next = 0

    def offline(self):
        self.db.execute(
            "UPDATE worker_status SET valid_until=now() WHERE kind=ANY(%s)", (ROUTES,)
        )
        self.next = 0

    async def wait_idle(self, participant, stopped):
        # The task lock has been released. Poll only PostgreSQL between
        # readiness checks, never spawn a CUDA identity process every second.
        for _ in range(12):
            if stopped():
                return
            participant.checkpoint()
            if self.db.execute(
                """SELECT 1 FROM jobs WHERE source_type='upload' AND state='queued'
                   AND asr_engine='paraformer' AND deleted_at IS NULL
                   AND available_at<=clock_timestamp() AND cancel_requested_at IS NULL
                   AND attempt_count<3 LIMIT 1"""
            ).fetchone():
                return
            await asyncio.sleep(1)

    def publish(self):
        if monotonic() >= self.next:
            # Replace all route flags atomically, fenced by the live PG session lock.
            self.db.execute(
                """INSERT INTO worker_status(kind,valid_until)
                   SELECT name,clock_timestamp() + CASE WHEN name=ANY(%s)
                       THEN interval '30 seconds' ELSE interval '0 seconds' END
                   FROM unnest(%s::text[]) AS route(name)
                   ON CONFLICT(kind) DO UPDATE SET valid_until=excluded.valid_until""",
                (list(self.routes), ROUTES),
            )
            self.next = monotonic() + 5


async def gpu(connect, control_connect, storage, stopped, *, single=False):
    from app.workers.gpu_admission import GpuAdmission
    from app.workers.whisper_worker import build_provider, registered_registry, serve

    # Use the original registered control database and device. The Web DB only
    # owns jobs, transcripts and heartbeat data. No registration or mode change.
    tools = Path(__file__).resolve().parents[4] / "tools"
    if single:
        from app.release.single_gpu import SingleRegistry
        from app.release.single_gpu import connect as local_control

        registry = SingleRegistry()
        control_connect = local_control
    elif (
        Path(os.getenv("LCS_GPU_MODE_PATH", "")) != tools / "c1-multiuser/service/mode.json"
        or Path(os.getenv("LCS_GPU_LOCK_PATH", "")) != tools / "gpu-d1/gpu0.lock"
        or not os.getenv("LCS_GPU_INSTALLATION_ID")
    ):
        raise RuntimeError("Missing registered local installation settings")
    else:
        registry = registered_registry(control_connect, os.environ)
    if not single and (
        registry.path != tools / "c1-multiuser/service/mode.json"
        or registry.gpu_path != tools / "gpu-d1/gpu0.lock"
    ):
        raise RuntimeError("Unregistered device scope")
    mode = registry.read()
    if registry.laboratory_only or mode["mode"] != "legacy" or mode["state"] != "STOPPED":
        raise RuntimeError("No authorized task-level installation")
    with control_connect() as state:
        if state.execute(
            "SELECT lock_path,host FROM gpu_admission WHERE resource='gpu0'"
        ).fetchall() != [(str(registry.gpu_path), socket.gethostname())]:
            raise RuntimeError("Missing or mismatched GPU registration")
    if not registry.gpu_path.is_file() or not registry.lock_path.is_file():
        raise RuntimeError("Missing registered locks")
    env = dict(
        os.environ,
        LOCALCLIPSCRIBE_ASR_ENGINE="paraformer",
        LCS_PARAFORMER_MODE="task-jsonl",
        LCS_STRICT_RUNTIME_IDENTITY="1",
    )
    manifest = Path(env["PARAFORMER_MODEL_MANIFEST"])
    if not manifest.is_absolute() or not manifest.is_file():
        raise RuntimeError("Audited D2-A manifest required")
    os.environ["LCS_PARAFORMER_MANIFEST"] = str(manifest)
    if not shutil.which(env.get("FFMPEG_PATH", "ffmpeg")):
        raise RuntimeError("FFmpeg required")
    provider = build_provider(storage, env)
    with connect() as db:
        db.autocommit = True
        live = LiveGPU(db)

        class Admission(GpuAdmission):
            verified = False

            def idle(self):
                if (self.verified or live.routes == {"gpu:standby"}) and not stopped():
                    live.publish()

            def acquire(self):
                self.verified = False
                acquired = super().acquire()
                if not acquired:
                    live.offline()
                    if picker:
                        picker.first = True
                return acquired

            def checkpoint(self):
                super().checkpoint()
                if self.verified:
                    if stopped():
                        self.verified = False
                        live.offline()
                    else:
                        live.publish()

        gate = Admission(control_connect, "paraformer", lock_path=registry.gpu_path)

        if single:
            from app.workers.gpu_admission import DeviceHandle

            gate.successor = registry
            gate.device = DeviceHandle(registry.gpu_path, read_only=True)

        picker = None
        if single:
            with control_connect() as control:
                live.multi = control.execute(
                    "SELECT (to_jsonb(g)->>'multi_model')::boolean FROM public.lcs_single_gpu g"
                ).fetchall() == [(True,)]
            if live.multi:
                from app.release.gpu_tasks import Tasks

                picker = Tasks(connect, db, provider, storage, env, live, registry.receipt["device"])

        def ready(authority):
            gate.verified = True
            authority.checkpoint()

        try:
            await serve(
                BetaQueue(connect, Limits.load()) if picker else Queue(connect),
                storage,
                provider,
                engine="paraformer",
                admission=gate,
                mode_registry=registry,
                on_ready=ready,
                stopped=stopped,
                select_task=picker,
                wait_idle=lambda participant: (
                    asyncio.sleep(1) if picker else live.wait_idle(participant, stopped)
                ),
            )
        finally:
            live.offline()
