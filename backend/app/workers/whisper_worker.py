"""Local upload transcription worker using the fenced queue and Whisper adapter."""

import asyncio
import hashlib
import os
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit
from uuid import UUID

import psycopg

from app.core.domain import ASROptions, AssetRef
from app.core.execution import ExecutionContext
from app.core.provider_errors import ProviderError, ProviderErrorCode
from app.services.storage.local import LocalStorage
from app.services.transcription.paraformer import ParaformerProvider
from app.services.transcription.runtime_identity import paraformer_identity, whisper_identity
from app.services.transcription.whisper import WhisperProvider
from app.workers.checkpoints import ChunkCheckpoints, ChunkKey
from app.workers.execution_authority import LegacyAuthority, require_authority
from app.workers.gpu_admission import GpuAdmission
from app.workers.manager_modes import ModeRegistry, ModeRejected
from app.workers.queue import LeaseLost, Queue
from app.workers.resource_metrics import record


def connection_factory(dsn):
    def connect():
        db = psycopg.connect(dsn)
        try:
            db.execute("SET ROLE app_worker")
            db.commit()
            return db
        except BaseException:
            db.close()
            raise

    return connect


async def run_once(queue, storage, provider, *, max_seconds=7200, engine="whisper", gpu_guard=None, execution_authority=None):
    authority=require_authority(execution_authority)
    claim = queue.claim(source_type="upload", engine=engine, ownership_check=authority.checkpoint)
    if claim is None:
        return False
    authority.checkpoint()
    asset = AssetRef(claim.user_id, claim.asset_id)
    asset_row = queue.asset(claim)
    authority.checkpoint()
    if asset_row is None:
        queue.finish(claim, "ASSET_NOT_READY", ownership_check=authority.checkpoint)
        return True

    last_heartbeat = [0.0]
    last_cancel_check = [0.0]
    last_cancelled = [False]

    def cancelled():
        authority.checkpoint()
        now = monotonic()
        if now - last_heartbeat[0] >= 15:
            if not queue.heartbeat(claim):
                return True
            last_heartbeat[0] = now
        if now - last_cancel_check[0] >= 2:
            last_cancelled[0] = queue.cancelled(claim)
            last_cancel_check[0] = now
        return last_cancelled[0]

    def progress(phase, percent):
        authority.checkpoint()
        if not queue.progress(claim, phase, percent):
            raise ProviderError(ProviderErrorCode.CANCELLED)

    checkpoints = ChunkCheckpoints(queue.connect)

    def load_chunk(plan, ordinal, pcm_hash, start_frame, frames):
        authority.checkpoint()
        return checkpoints.load(claim, ChunkKey(plan, ordinal, pcm_hash, start_frame, frames), ownership_check=authority.checkpoint)

    def on_chunk(plan, ordinal, pcm_hash, start_frame, frames, payload):
        authority.checkpoint()
        checkpoints.save(claim, ChunkKey(plan, ordinal, pcm_hash, start_frame, frames), payload, ownership_check=authority.checkpoint)

    ctx = ExecutionContext(
        claim.user_id,
        claim.job_id,
        claim.token,
        monotonic() + max_seconds + 300,
        is_cancelled=cancelled,
        on_progress=progress,
        on_chunk=on_chunk,
        load_chunk=load_chunk,
        gpu_guard=authority,
    )
    try:
        media_path = storage.path_for(asset, ctx)
        if media_path.stat().st_size != asset_row[1]:
            queue.finish(claim, "ASSET_INTEGRITY_FAILED", ownership_check=authority.checkpoint)
            return True
        digest = hashlib.sha256()
        with media_path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                ctx.checkpoint()
                digest.update(block)
        if digest.hexdigest() != asset_row[2]:
            queue.finish(claim, "ASSET_INTEGRITY_FAILED", ownership_check=authority.checkpoint)
            return True
        linked = getattr(provider, "linked", None)
        key = linked.key(queue, claim, asset_row[2]) if linked else None
        cached = linked.get(key) if key else None
        result = cached or await provider.transcribe(asset, ASROptions(), ctx)
        ctx.checkpoint()
        authority.checkpoint()
        if not queue.persist_result(claim, result, ownership_check=authority.checkpoint):
            queue.finish(claim, "CANCELLED", ownership_check=authority.checkpoint)
        elif key:
            if not cached:
                linked.save(key, result)
            if getattr(linked, "engine", None):
                try:
                    from app.release import catalogue
                    with queue.connect() as db:
                        row = db.execute("""SELECT source_url FROM jobs WHERE id=%s
                            AND user_id=%s AND state='completed' AND deleted_at IS NULL""",
                            (claim.job_id, claim.user_id)).fetchone()
                    if row:
                        catalogue.completed(key, linked.engine, result, claim.job_id, row[0])
                except Exception:
                    import logging
                    logging.getLogger(__name__).warning("Public indexing failed after commit")
    except ModeRejected:
        raise
    except LeaseLost:
        # Transaction already rolled back; recovery owns the expired job.
        return True
    except ProviderError as exc:
        authority.checkpoint()
        queue.finish(claim, exc.code.value, retryable=exc.retryable, ownership_check=authority.checkpoint)
    except Exception:  # noqa: BLE001 -- ownership is rechecked; no stale failure publication
        import logging
        logging.getLogger(__name__).exception("GPU worker job failed")
        authority.checkpoint()
        queue.finish(claim, "WORKER_ERROR", retryable=True, ownership_check=authority.checkpoint)
    return True


def registered_registry(connect,env):
    path=env.get('LCS_GPU_MODE_PATH');gpu=env.get('LCS_GPU_LOCK_PATH')
    expected=env.get('LCS_GPU_INSTALLATION_ID')
    if not path or not gpu or not expected or not Path(path).is_absolute() or not Path(gpu).is_absolute():
        raise ModeRejected('trusted installation configuration required')
    registry=ModeRegistry(connect,path,gpu)
    if registry.installation()['installation_id']!=expected:
        raise ModeRejected('installation identity mismatch')
    registry.read();registry._recovery_fence()
    return registry


# On unconfirmed child-handle cleanup retain the OS lifetime until process exit.
# One failed owner per process; the entry exits rather than taking more work.
_RETAINED_OWNER=None


def release_gpu(authority):
    from app.workers.gpu_admission import DeviceHandle
    global _RETAINED_OWNER
    gpu=authority.gpu
    if gpu is None:return
    # Keep the D1 DB lock while proving no inherited physical handle remains.
    proof=DeviceHandle(gpu.device.path, read_only=True) if getattr(gpu.device,'read_only',False) else DeviceHandle(gpu.device.path)
    try:
        gpu.device.close()
        if not proof.acquire():raise ModeRejected('inherited physical handle remains')
    except BaseException as error:
        authority.retained=True;_RETAINED_OWNER=authority
        authority.participation.registry.quarantine('legacy')
        raise ModeRejected('model cleanup unconfirmed; OS lifetime retained') from error
    finally:proof.close()
    gpu.release(gpu.owner);authority.gpu=None


async def serve(queue,storage,provider,poll_seconds=1,*,engine='whisper',admission=None,mode_registry=None, on_ready=None, stopped=None, wait_idle=None, select_task=None):
    if _RETAINED_OWNER is not None:raise ModeRejected('prior cleanup quarantined')
    registry=mode_registry or registered_registry(queue.connect,os.environ)
    if registry.laboratory_only:raise ModeRejected('laboratory registry cannot authorize formal Worker')
    registry.installation();registry.read()
    participant=registry.participate('legacy')
    authority=LegacyAuthority(participant)
    try:
        while stopped is None or not stopped():
            participant.checkpoint()
            queue.recover()
            participant.checkpoint()
            gate=admission or GpuAdmission(queue.connect,engine,lock_path=registry.gpu_path)
            if gate.device.path!=registry.gpu_path:raise ModeRejected('GPU and installation mismatch')
            if select_task:
                engine, provider = select_task()
                if not engine:
                    gate.idle()
                    await asyncio.sleep(1)
                    continue
                gate.engine = engine
            if not gate.acquire():
                await asyncio.sleep(poll_seconds);continue
            authority.gpu=gate
            try:
                authority.checkpoint()
                identity=getattr(provider,'runtime_identity',None)
                if identity is not None:
                    identity(ExecutionContext(UUID(int=0),UUID(int=0),gate.owner,monotonic()+30,gpu_guard=authority))
                if on_ready is not None:
                    authority.checkpoint()
                    on_ready(authority)
                if stopped is not None and stopped():
                    break
                if engine == "qwen" and select_task:
                    worked = await provider(authority)
                else:
                    worked=await run_once(queue,storage,provider,engine=engine,gpu_guard=authority,execution_authority=authority)
                authority.checkpoint()
            finally:
                release_gpu(authority)
            if not worked:
                if wait_idle is None:
                    await asyncio.sleep(poll_seconds)
                else:
                    await wait_idle(participant)
        if hasattr(registry, "clean_stop"):
            registry.clean_stop()
    finally:
        if not authority.retained:participant.close()


def build_provider(storage, env):
    engine = env.get("LOCALCLIPSCRIBE_ASR_ENGINE", "whisper")
    ffmpeg = env.get("FFMPEG_PATH", "ffmpeg")
    if engine == "whisper":
        batch = env.get("LCS_WHISPER_MODE", "multi-file" if env.get("LCS_STRICT_RUNTIME_IDENTITY") == "1" else "per-chunk") == "multi-file"
        if batch and env.get("WHISPER_CPP_VERSION", "1.9.6") != "1.9.6":
            raise ValueError("multi-file completion protocol requires attested whisper.cpp 1.9.6")
        return WhisperProvider(
            storage,
            executable=env["WHISPER_CPP_PATH"],
            batch=batch,
            model_path=Path(env["WHISPER_MODEL_PATH"]),
            model_version=env.get("WHISPER_MODEL_VERSION", "whisper-local"),
            ffmpeg=ffmpeg,
            runtime_identity=(
                lambda ctx: whisper_identity(
                    Path(env["WHISPER_MODEL_PATH"]),
                    env["WHISPER_CPP_PATH"],
                    env.get("WHISPER_CPP_VERSION", "1.9.6" if batch else None),
                    ctx,
                )
            )
            if env.get("LCS_STRICT_RUNTIME_IDENTITY") == "1"
            else None,
        )
    if engine == "paraformer":
        python = Path(env["PARAFORMER_PYTHON"]).resolve()
        script = Path(env["PARAFORMER_RUNNER"]).resolve()
        if not python.is_file() or not script.is_file():
            raise ValueError("Paraformer Python and runner must exist")
        return ParaformerProvider(
            storage,
            python=str(python),
            runner_script=script,
            model_version=env.get("PARAFORMER_MODEL_VERSION", "paraformer-zh"),
            model_fingerprint=env.get("PARAFORMER_MODEL_FINGERPRINT"),
            task_session=env.get("LCS_PARAFORMER_MODE","task-jsonl") != "per-chunk",
            ffmpeg=ffmpeg,
            runtime_identity=(
                lambda ctx: paraformer_identity(
                    env["PARAFORMER_MODEL_MANIFEST"], script, python, ctx
                )
            )
            if env.get("LCS_STRICT_RUNTIME_IDENTITY") == "1"
            else None,
        )
    raise ValueError("unsupported ASR engine")


def main():
    startup = monotonic()
    os.environ.setdefault(
        "LCS_RESOURCE_METRICS",
        str(Path(__file__).resolve().parents[3] / "var" / "resource-metrics.jsonl"),
    )
    dsn = os.environ["TEST_DATABASE_URL"]
    parsed = urlsplit(dsn)
    if (
        parsed.hostname != "127.0.0.1"
        or parsed.path != "/localclipscribe_test"
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("local test database required")
    connect = connection_factory(dsn)
    registry=registered_registry(connect,os.environ)
    queue = Queue(connect)
    storage = LocalStorage(Path(os.environ.get("LOCALCLIPSCRIBE_STORAGE", "./var/private-assets")))
    env = dict(os.environ, LCS_STRICT_RUNTIME_IDENTITY="1")
    if env.get("LOCALCLIPSCRIBE_ASR_ENGINE", "whisper") == "paraformer":
        if not env.get("PARAFORMER_MODEL_MANIFEST"):
            raise ValueError("D1 requires an audited local Paraformer model manifest")
        env["LCS_PARAFORMER_MANIFEST"] = env["PARAFORMER_MODEL_MANIFEST"]
        os.environ["LCS_PARAFORMER_MANIFEST"] = env["PARAFORMER_MODEL_MANIFEST"]
    lock_path = env.get("LCS_GPU_LOCK_PATH")
    if not lock_path or not Path(lock_path).is_absolute():
        raise ValueError("LCS_GPU_LOCK_PATH must be a shared absolute machine-local path")
    admission = GpuAdmission(
        connect, env.get("LOCALCLIPSCRIBE_ASR_ENGINE", "whisper"), lock_path=lock_path
    )
    provider = build_provider(storage, env)
    record(
        "worker_ready",
        engine=env.get("LOCALCLIPSCRIBE_ASR_ENGINE", "whisper"),
        startup_seconds=monotonic() - startup,
    )
    asyncio.run(
        serve(
            queue,
            storage,
            provider,
            engine=os.environ.get("LOCALCLIPSCRIBE_ASR_ENGINE", "whisper"),
            admission=admission,
            mode_registry=registry,
        )
    )


if __name__ == "__main__":
    main()
