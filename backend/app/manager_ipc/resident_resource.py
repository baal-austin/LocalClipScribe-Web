"""Resident Paraformer adapter, reusing D2-A model code and bounded session I/O."""

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from uuid import uuid4

from app.core.execution import ExecutionContext
from app.services.transcription.paraformer_session import ParaformerSession, WindowsTaskJob
from app.services.transcription.runtime_identity import (
    canonical_digest,
    digest_file,
    paraformer_identity,
)
from app.workers.resource_metrics import gpu_sample

from .monitoring import EventBuffer
from .process_tree import terminate_tree
from .winpipe import Peer

PROTOCOL = "lcs-paraformer-resident-v2"
ACK = "C106A_REAL_CUDA_EXPERIMENT"


def model_environment():
    """The model child receives runtime configuration, never database/API credentials."""
    allowed = {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "PROGRAMDATA",
        "CUDA_VISIBLE_DEVICES",
        "CUDA_DEVICE_ORDER",
        "CUDA_PATH",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "MODELSCOPE_CACHE",
        "HF_HOME",
        "TRANSFORMERS_CACHE",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
    }
    result = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    result["PYTHONNOUSERSITE"] = "1"
    return result


class ResidentSession(ParaformerSession):
    async def boot(self, manifest, generation):
        self.ctx.checkpoint()
        self.started = time.monotonic()
        self.job = WindowsTaskJob()
        self.process = await asyncio.create_subprocess_exec(
            self.python,
            "-u",
            str(self.script),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=8 * 1024 * 1024 + 1,
            env=model_environment(),
            creationflags=4 | 0x08000000,
            **self.ctx.gpu_guard.child_options(),
        )
        # Fence the launcher before any Python/model code runs. Descendants
        # inherit this non-breakaway Job, including a virtualenv launcher child.
        self.job.assign(self.process.pid, self.process.pid)
        self.launcher_fenced = True
        api = self.job.api
        handle = api.OpenProcess(0x0800, False, self.process.pid)
        if not handle:
            raise OSError("resident resume handle unavailable")
        try:
            import ctypes
            from ctypes import wintypes as w
            native = ctypes.WinDLL("ntdll")
            native.NtResumeProcess.argtypes = [w.HANDLE]
            if native.NtResumeProcess(handle) != 0:
                raise OSError("resident resume failed")
        finally:
            api.CloseHandle(handle)
        self.stderr_task = asyncio.create_task(self._stderr())
        hello = await self._read(10)
        if (
            hello.get("protocol") != PROTOCOL
            or hello.get("type") != "hello"
            or type(hello.get("pid")) is not int
        ):
            raise ValueError("resident hello rejected")
        self.job.assign(self.process.pid, hello["pid"])
        await self._write(
            {
                "type": "start",
                "parent_pid": os.getpid(),
                "root": str(self.root),
                "manifest": str(manifest),
                "model_generation": str(generation),
            }
        )
        ready = await self._read(180)
        if (
            ready.get("type") != "ready"
            or ready.get("device") != "cuda"
            or ready.get("protocol") != PROTOCOL
            or ready.get("model_generation") != str(generation)
        ):
            raise ValueError("resident CUDA readiness rejected")
        return hello, ready


class ParaformerResourceAdapter:
    def __init__(
        self,
        *,
        acknowledgement,
        python,
        runner,
        legacy_runner,
        manifest,
        spool,
        model_version="paraformer-zh",
    ):
        if acknowledgement != ACK:
            raise ValueError("real CUDA experiment disabled")
        self.python, self.runner, self.legacy_runner = map(Path, (python, runner, legacy_runner))
        self.manifest, self.spool = Path(manifest), Path(spool).resolve()
        self.model_version = model_version
        self.spool.mkdir(parents=True, exist_ok=True)
        self.session = None
        self.peer = None
        self.loads = 0
        self.identity = None
        self.model_generation = None
        self.metrics = EventBuffer()
        self.cancelled = threading.Event()
        self.stop_loading = threading.Event()
        self.loop = None
        self.thread = None
        self.active = None

    @property
    def process(self):
        return self.session.process if self.session else None

    def call(self, coroutine, timeout=200):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)

    def initialize(self, protection):
        started = time.monotonic()
        self.cancelled.clear()
        self.model_generation = uuid4()
        if self.loop is None:
            self.loop = asyncio.new_event_loop()
            self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
            self.thread.start()
        ctx = ExecutionContext(
            uuid4(),
            uuid4(),
            self.model_generation,
            time.monotonic() + 190,
            is_cancelled=lambda: self.cancelled.is_set() or self.stop_loading.is_set(),
            gpu_guard=protection,
        )
        expected = json.loads(self.manifest.read_text())
        # Preflight verifies actual files, then the model child independently attests CUDA/runtime.
        base = paraformer_identity(
            self.manifest,
            self.legacy_runner,
            self.python,
            ctx,
            runtime_query=lambda: expected["runtime"],
        )
        self.identity = canonical_digest(
            {
                "base": base,
                "protocol": PROTOCOL,
                "runner": digest_file(self.runner),
                "adapter": digest_file(Path(__file__)),
                "engine": digest_file(self.legacy_runner.with_name("paraformer_engine.py")),
                "coordinator": digest_file(Path(__file__).with_name("resident_runtime.py")),
                "endpoint": digest_file(Path(__file__).with_name("resident_endpoint.py")),
                "auto_model_sha256": expected["auto_model_sha256"],
                "cache_policy": "reset-before-and-after-each-request-v2",
            }
        )
        self.session = ResidentSession(
            str(self.python), self.runner, self.spool, ctx, init_timeout=180, request_timeout=600
        )
        try:
            hello, ready = self.call(self.session.boot(self.manifest, self.model_generation))
        except BaseException:
            self.close()
            raise
        self.peer = Peer(hello["pid"])
        if ready.get("auto_model_sha256") != expected["auto_model_sha256"]:
            raise ValueError("actual FunASR code differs")
        self.loads += 1
        self.metrics.append(
            {
                "event": "model_loaded",
                "pid": self.peer.pid,
                "model_generation": str(self.model_generation),
                "runtime_identity": self.identity,
                "model_load_seconds": ready["model_load_seconds"],
                "ready_seconds": time.monotonic() - started,
                "device": "cuda",
            }
        )

    def alive(self):
        return (
            self.peer is not None
            and self.peer.alive()
            and self.process is not None
            and self.process.returncode is None
        )

    async def _exchange(self, request, typ):
        await self.session._write(request)
        result = await self.session._read(600)
        if request.get("type") == "infer" and result.get("type") == "inference_started":
            if (
                result.get("model_generation") != str(self.model_generation)
                or result.get("task_id") != self.active
                or result.get("request_id") != request["request_id"]
                or result.get("device") != "cuda"
            ):
                raise ValueError("CUDA inference start identity")
            self.metrics.append(
                {
                    "event": "model_inference_started",
                    "time": time.time(),
                    "task_id": self.active,
                    "ordinal": request["ordinal"],
                    "pid": self.peer.pid,
                }
            )
            result = await self.session._read(600)
        if result.get("type") != typ or result.get("model_generation") != str(
            self.model_generation
        ):
            raise ValueError("resident response identity")
        return result

    def begin(self, task_id, ctx):
        if self.active is not None:
            raise ValueError("model already serving a task")
        self.session.ctx = ctx
        self.active = str(task_id)
        result = self.call(
            self._exchange(
                {
                    "type": "begin",
                    "task_id": self.active,
                    "model_generation": str(self.model_generation),
                },
                "begun",
            )
        )
        if result.get("task_id") != self.active:
            raise ValueError("task mismatch")

    def infer(self, chunk, ordinal, hotwords_id):
        rid = str(uuid4())
        t = time.monotonic()
        response = self.call(
            self._exchange(
                {
                    "type": "infer",
                    "task_id": self.active,
                    "model_generation": str(self.model_generation),
                    "request_id": rid,
                    "ordinal": ordinal,
                    "chunk_id": chunk["chunk_id"],
                    "duration_ms": chunk["duration_ms"],
                    "hotwords_id": hotwords_id,
                },
                "result",
            ),
            620,
        )
        if response.get("request_id") != rid or response.get("task_id") != self.active:
            raise ValueError("chunk response mismatch")
        self.metrics.append(
            {
                "event": "chunk_inferred",
                "ordinal": ordinal,
                "seconds": time.monotonic() - t,
                "inference_seconds": response.get("inference_seconds"),
                "model_generation": str(self.model_generation),
                "task_id": self.active,
            }
        )
        return response["structured_result"]

    def end(self):
        result = self.call(
            self._exchange(
                {
                    "type": "end",
                    "task_id": self.active,
                    "model_generation": str(self.model_generation),
                },
                "ended",
            )
        )
        if result.get("task_id") != self.active:
            raise ValueError("task end mismatch")
        self.active = None
        self.session.stderr_tail = b""

    def close(self):
        if self.session is None:
            return
        self.cancelled.set()
        t = time.time()
        self.metrics.append({"event": "unload_started", "time": t, "gpu": gpu_sample()})
        session = self.session
        count = 0
        if session.process and not getattr(session,"launcher_fenced",False) and session.process.returncode is None:
            # Assignment failed before resume: terminate the pinned suspended
            # launcher explicitly. Never release GPU protection on mere timeout.
            session.process.kill()
            self.call(session.process.wait(),5)
        if session.job and session.job.handle:
            count = terminate_tree(session.job, self.peer, 10)
            if session.process:
                self.call(session.process.wait(), 5)
            session.job.close()
        if self.peer:
            self.peer.close()
        self.metrics.append(
            {
                "event": "model_process_exited",
                "time": time.time(),
                "active_processes": count,
                "gpu": gpu_sample(),
            }
        )
        if session.stderr_task:
            self.call(self._finish_io(session), 3)
        self.peer = None
        self.session = None
        self.active = None

    async def _finish_io(self, session):
        session.stderr_task.cancel()
        await asyncio.gather(session.stderr_task, return_exceptions=True)
        session.stderr_tail = b""
        if session.process:
            session.process._transport.close()

    def finish(self):
        self.close()
        if self.loop:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(3)
            self.loop.close()
            self.loop = None
