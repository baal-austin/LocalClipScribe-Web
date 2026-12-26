"""Explicit real-result Worker; reuses the accepted Provider and atomic persistence."""

import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

from app.core.domain import ASROptions
from app.manager_ipc.client import connect as ipc_connect
from app.manager_ipc.monitoring import write_event
from app.manager_ipc.protocol import Kind
from app.manager_ipc.remote_session import RemoteSession
from app.manager_ipc.resident_config import configuration, connection
from app.manager_ipc.resident_resource import PROTOCOL
from app.services.storage.local import LocalStorage
from app.services.transcription.paraformer import ParaformerProvider
from app.workers.execution_authority import ManagerRequestAuthority
from app.workers.manager_worker import ScopedQueue
from app.workers.queue import Queue
from app.workers.whisper_worker import run_once


class RealScopedQueue(ScopedQueue):
    ALLOWLIST = "lcs_manager_auth.real_job_allowlist"

    def claim(self, *args, **kwargs):
        claim = super().claim(*args, **kwargs)
        self.current = claim
        return claim

    def persist_result(self, claim, result, *, ownership_check=None):
        self.require_scope(claim)
        return Queue.persist_result(self, claim, result, ownership_check=ownership_check)


class ResidentWorker:
    def __init__(self, *, queue, storage, cfg, observe=None):
        self.queue, self.storage, self.cfg = queue, storage, cfg
        self.instance = uuid4()
        self.observe = observe or (lambda event, **data: None)

    def once(self):
        cfg = self.cfg
        session = ipc_connect(
            cfg["key_path"], cfg["server_sids"], worker=self.instance, timeout=5, max_requests=128
        )
        rid = uuid4()
        try:
            session.send(Kind.INFER, rid, {"action": "reserve"})
            admitted = None
            for phase in ("queued", "admitted"):
                kind, actual, data = session.receive(cfg.get("reserve_timeout", 30))
                if (
                    kind != Kind.INFER_ACCEPTED
                    or actual != rid
                    or data.get("test_only") is not False
                    or data.get("runtime") != PROTOCOL
                    or data.get("phase") != phase
                    or data.get("model_version") != cfg["model_version"]
                ):
                    raise ValueError("real Manager required")
                admitted = data
            confirm = uuid4()
            session.send(
                Kind.INFER,
                confirm,
                {"action": "confirm", "reservation_id": admitted["reservation_id"]},
            )
            kind, actual, data = session.receive(5)
            if (
                kind != Kind.INFER_ACCEPTED
                or actual != confirm
                or data.get("phase") != "confirmed"
                or data.get("test_only") is not False
                or data.get("runtime_identity") != admitted["runtime_identity"]
                or data.get("model_generation") != admitted["model_generation"]
            ):
                raise ValueError("real reservation expired")
            self.queue.recover()

            def factory(python, runner, root, ctx):
                return RemoteSession(
                    root,
                    ctx,
                    session=session,
                    queue=self.queue,
                    claim=self.queue.current,
                    spool=cfg["spool"],
                    reservation=admitted["reservation_id"],
                    identity=admitted["runtime_identity"],
                    model_generation=admitted["model_generation"],
                    model_version=cfg["model_version"],
                    observe=self.observe,
                )

            from app.manager_ipc import remote_session

            provider = ParaformerProvider(
                self.storage,
                runner_script=Path(cfg["legacy_runner"]),
                model_version=cfg["model_version"],
                ffmpeg=cfg["ffmpeg"],
                task_session=True,
                runtime_identity=lambda ctx: admitted["runtime_identity"],
                session_factory=factory,
                session_protocol=PROTOCOL,
                session_client_file=remote_session.__file__,
            )
            requested = cfg.get("asr_options", {})
            options = ASROptions(
                model=requested.get("model", "auto"),
                language=requested.get("language", "auto"),
                terms=tuple(requested.get("terms", [])),
            )

            self_worker = self

            class RequestProvider:
                async def transcribe(self, asset, ignored, ctx):
                    try:
                        return await provider.transcribe(asset, options, ctx)
                    except Exception as error:
                        self_worker.observe("provider_error", error_type=type(error).__name__)
                        raise

            self.observe(
                "admitted",
                manager_generation=str(session.generation),
                model_generation=admitted["model_generation"],
            )
            return asyncio.run(
                run_once(self.queue, self.storage, RequestProvider(), engine="paraformer", execution_authority=ManagerRequestAuthority(session,self.instance,data))
            )
        finally:
            session.close()


def main():
    cfg = configuration("LCS_PARAFORMER_MANAGER_WORKER_EXPERIMENT")
    if any(
        os.environ.get(k)
        for k in ("LCS_RESIDENT_READER_DATABASE_URL", "LCS_RESIDENT_GPU_DATABASE_URL")
    ):
        raise ValueError("WORKER_MANAGER_CREDENTIAL_REFUSED")
    queue = RealScopedQueue(
        connection(os.environ["LCS_RESIDENT_WORKER_DATABASE_URL"], "app_worker"),
        cfg["user_id"],
        cfg["job_ids"],
    )

    def observe(event, **data):
        if cfg.get("events"):
            import time

            write_event(cfg["events"], dict(event=event, time=time.time(), pid=os.getpid(), **data))

    worker = ResidentWorker(
        queue=queue, storage=LocalStorage(Path(cfg["storage"])), cfg=cfg, observe=observe
    )
    print(json.dumps({"processed": worker.once(), "runtime": PROTOCOL}))


if __name__ == "__main__":
    main()
