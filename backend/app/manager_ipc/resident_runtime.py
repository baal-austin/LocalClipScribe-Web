"""Explicit real CUDA coordinator. FakeResourceAdapter is never accepted here."""

import base64
import contextlib
import ctypes
import hashlib
import json
import threading
import time
import wave
from ctypes import wintypes as w
from pathlib import Path

from app.core.execution import ExecutionContext
from app.services.transcription.paraformer import parse_funasr_result
from app.workers.gpu_admission import GpuAdmission

from .authorization import identifier
from .fake_resource import CleanupUnconfirmed
from .protocol import Kind
from .resident_resource import ACK, PROTOCOL, ParaformerResourceAdapter
from .state_machine import StateRejected, _LifecycleRuntime


class ResidentProtection:
    def __init__(self, registry, gpu_connect):
        self.registry = registry
        self.participant = None
        self.lock = threading.RLock()
        self.gpu = GpuAdmission(gpu_connect, "paraformer", lock_path=registry.gpu_path)
        self.device = self.gpu.device

    def acquire(self):
        with self.lock:
            if self.registry.read()["state"] == "QUARANTINED":
                raise CleanupUnconfirmed("MODE_QUARANTINED")
            self.participant = self.registry.participate("manager")
            if not self.gpu.acquire():
                raise StateRejected("D1_GPU_UNAVAILABLE")

    def checkpoint(self):
        with self.lock:
            self.participant.checkpoint()
            self.gpu.db.execute("SELECT 1")
            self.gpu.checkpoint()

    def child_options(self):
        with self.lock:
            self.checkpoint()
            return self.gpu.child_options()

    def close(self):
        with self.lock:
            self.gpu.close()
            if self.participant:
                self.participant.close()
                self.participant = None


@contextlib.contextmanager
def pinned_file(path, root):
    path = Path(path)
    for ancestor in [path, *path.parents]:
        if ancestor.exists() and ancestor.lstat().st_file_attributes & 0x400:
            raise ValueError("reparse input refused")
        if ancestor == root:
            break
    if root not in path.resolve().parents:
        raise ValueError("input outside spool")
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    api.CreateFileW.restype = w.HANDLE
    api.CloseHandle.argtypes = [w.HANDLE]
    handle = api.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if handle == w.HANDLE(-1).value:
        raise OSError("exclusive read lease unavailable")
    try:
        yield path
    finally:
        api.CloseHandle(handle)


class ParaformerRuntime(_LifecycleRuntime):
    ACK = ACK
    ADAPTER = ParaformerResourceAdapter
    RESOURCE_TAG = "CUDA"

    def __init__(
        self,
        *,
        enabled=False,
        acknowledgement=None,
        registry,
        verifier,
        journal,
        adapter,
        gpu_connect,
        idle_seconds=60,
    ):
        super().__init__(
            enabled=enabled,
            laboratory_ack=acknowledgement,
            registry=registry,
            verifier=verifier,
            journal=journal,
            adapter=adapter,
            idle_seconds=idle_seconds,
            reservation_seconds=120,
            execution_seconds=3600,
        )
        self.guard = ResidentProtection(registry, gpu_connect)
        self.asset_lock = threading.RLock()

    def _send(self, session, kind, rid, data):
        try:
            session.send(
                kind,
                rid,
                dict(
                    data,
                    test_only=False,
                    runtime=PROTOCOL,
                    model_generation=str(self.adapter.model_generation),
                    runtime_identity=self.adapter.identity,
                    model_version=self.adapter.model_version,
                ),
                2,
            )
            return True
        except Exception:  # noqa: BLE001 -- disconnect must never publish success
            return False

    def execute(self, session, rid, data):
        with self.condition:
            slot = self.active
            if (
                slot is None
                or slot.session is not session
                or slot.execution is not None
                or slot.cancelled.is_set()
                or data.get("reservation_id") != str(slot.reservation)
                or self.state not in {"READY", "DRAINING"}
            ):
                return self._send(session, Kind.ERROR, rid, {"code": "NO_ADMISSION"})
            if (
                set(data)
                != {
                    "action",
                    "reservation_id",
                    "authorization",
                    "task_id",
                    "chunks",
                    "hotwords_id",
                    "hotwords_sha256",
                    "model_generation",
                    "total_frames",
                }
                or data["model_generation"] != str(self.adapter.model_generation)
                or not isinstance(data["chunks"], list)
                or len(data["chunks"]) > 48
                or type(data["total_frames"]) is not int
                or not 0 < data["total_frames"] <= 7200 * 16000
            ):
                return self._send(session, Kind.ERROR, rid, {"code": "REAL_EXECUTE_SCHEMA"})
            identifier(data["task_id"])
            slot.acknowledged = set()
            slot.execution = (rid, data)
            self.condition.notify_all()

    def acknowledge(self, session, rid, data):
        with self.condition:
            slot = self.active
            if (
                slot is None
                or slot.session is not session
                or not slot.execution
                or data.get("target_request_id") != str(slot.execution[0])
                or data.get("task_id") != slot.execution[1]["task_id"]
                or data.get("ordinal") != getattr(slot, "awaiting", None)
            ):
                return self._send(session, Kind.ERROR, rid, {"code": "ACK_IDENTITY"})
            slot.acknowledged.add(data["ordinal"])
            self.condition.notify_all()

    def _chunks(self, slot, data, lease):
        directory = self.adapter.spool / data["task_id"]
        previous = -1
        previous_end = 0
        identifiers = set()
        for chunk in data["chunks"]:
            if set(chunk) != {
                "ordinal",
                "chunk_id",
                "pcm_sha256",
                "start_frame",
                "frame_count",
                "duration_ms",
            }:
                raise ValueError("chunk schema")
            i = chunk["ordinal"]
            frames = chunk["frame_count"]
            start = chunk["start_frame"]
            if (
                type(i) is not int
                or not previous < i < 48
                or type(start) is not int
                or start < 0
                or type(frames) is not int
                or frames <= 0
                or start < previous_end
                or type(chunk["duration_ms"]) is not int
                or start + frames > data["total_frames"]
            ):
                raise ValueError("chunk bounds")
            previous = i
            previous_end = start + frames
            identifier(chunk["chunk_id"])
            if chunk["chunk_id"] in identifiers:
                raise ValueError("duplicate chunk asset")
            identifiers.add(chunk["chunk_id"])
            path = lease.enter_context(
                pinned_file(directory / (chunk["chunk_id"] + ".wav"), self.adapter.spool)
            )
            with wave.open(str(path), "rb") as stream:
                if (
                    stream.getframerate(),
                    stream.getnchannels(),
                    stream.getsampwidth(),
                    stream.getnframes(),
                ) != (16000, 1, 2, frames):
                    raise ValueError("PCM mismatch")
                digest = hashlib.sha256()
                for block in iter(lambda: stream.readframes(65536), b""):
                    digest.update(block)
            if (
                digest.hexdigest() != chunk["pcm_sha256"]
                or (frames * 1000 + 15999) // 16000 != chunk["duration_ms"]
            ):
                raise ValueError("PCM digest mismatch")
        if data["hotwords_id"] is not None:
            identifier(data["hotwords_id"])
            hotwords = lease.enter_context(
                pinned_file(directory / (data["hotwords_id"] + ".txt"), self.adapter.spool)
            )
            if (
                hotwords.stat().st_size > 32768
                or hashlib.sha256(hotwords.read_bytes()).hexdigest() != data["hotwords_sha256"]
            ):
                raise ValueError("hotwords mismatch")

    def _run(self, slot):
        rid, data = slot.execution
        done = False

        def check():
            if slot.cancelled.is_set() or slot.session.closed or not slot.session.peer.alive():
                return True
            self.verifier.require(slot.ticket.authorization)
            return False

        try:
            slot.ticket = self.gate.begin(slot.session, rid, data["authorization"])
            with self.condition:
                if not self.draining:
                    self._move("RUNNING", "CUDA_TASK_AUTHORIZED")
            self._send(
                slot.session,
                Kind.INFER_ACCEPTED,
                rid,
                {"phase": "running", "task_id": data["task_id"]},
            )
            ctx = ExecutionContext(
                slot.ticket.authorization.user_id,
                slot.ticket.authorization.job_id,
                slot.ticket.authorization.claim_token,
                time.monotonic() + 3500,
                is_cancelled=check,
                gpu_guard=self.guard,
            )
            with contextlib.ExitStack() as lease:
                self._chunks(slot, data, lease)
                self.adapter.begin(data["task_id"], ctx)
                total_bytes = 0
                for chunk in data["chunks"]:
                    ctx.checkpoint()
                    payload = self.adapter.infer(chunk, chunk["ordinal"], data["hotwords_id"])
                    parse_funasr_result(
                        payload,
                        duration_ms=chunk["duration_ms"],
                        model_version=self.adapter.model_version,
                    )
                    ctx.checkpoint()
                    raw = json.dumps(
                        payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                    ).encode()
                    total_bytes += len(raw)
                    if total_bytes > 8 * 1024 * 1024:
                        raise ValueError("task result limit")
                    digest = hashlib.sha256(raw).hexdigest()
                    parts = (len(raw) + 32767) // 32768
                    slot.awaiting = chunk["ordinal"]
                    for part in range(parts):
                        encoded = base64.b64encode(raw[part * 32768 : (part + 1) * 32768]).decode()
                        blocks = [encoded[j : j + 8192] for j in range(0, len(encoded), 8192)]
                        if not self._send(
                            slot.session,
                            Kind.INFER_RESULT,
                            rid,
                            {
                                "type": "chunk",
                                "task_id": data["task_id"],
                                "ordinal": chunk["ordinal"],
                                "part": part,
                                "parts": parts,
                                "sha256": digest,
                                "blocks": blocks,
                            },
                        ):
                            raise RuntimeError("client disconnected")
                    deadline = time.monotonic() + 60
                    while chunk["ordinal"] not in slot.acknowledged:
                        ctx.checkpoint()
                        if time.monotonic() > deadline:
                            raise TimeoutError("checkpoint acknowledgement timeout")
                        slot.cancelled.wait(0.05)
                self.adapter.end()
                self.gate.finish(slot.session, slot.ticket)
            done = True
            if not self._send(
                slot.session,
                Kind.INFER_RESULT,
                rid,
                {"type": "task_complete", "task_id": data["task_id"]},
            ):
                raise RuntimeError("completion delivery failed")
            self._record_outcome(slot, "completed")
        except Exception as error:  # noqa: BLE001 -- public error type only, then kill/reset context
            self._record_outcome(slot, "cancelled" if slot.cancelled.is_set() else "failed")
            self._send(
                slot.session,
                Kind.ERROR,
                rid,
                {"code": "CUDA_TASK_FAILED", "error_type": type(error).__name__},
            )
        finally:
            if slot.ticket:
                self.gate.cancel(slot.ticket)
            if not done:
                self.adapter.close()
                with self.condition:
                    reload_resource = not self.draining or bool(self.queue)
                    if reload_resource:
                        self._move("LOADING", "CUDA_CONTEXT_RESET")
                if reload_resource:
                    self.adapter.initialize(self.guard)
                    with self.condition:
                        if self.draining and self.state != "DRAINING":
                            self._move("DRAINING", "CUDA_DRAIN_RELOADED")
            if hasattr(slot, "cancel_reply"):
                reply, target = slot.cancel_reply
                self._send(slot.session, Kind.CANCELLED, reply, {"target_request_id": str(target)})

    def _cleanup(self):
        self.adapter.finish()
        self.guard.close()
        self.adapter.metrics.append({"event": "gpu_handles_released", "time": time.time()})

    def snapshot(self):
        result = super().snapshot()
        result["model_pid"] = result.pop("fake_pid")
        result["launcher_pid"] = result.pop("fake_launcher_pid")
        metric_snapshot = self.adapter.metrics.snapshot()
        result.update(
            runtime=PROTOCOL,
            runtime_identity=self.adapter.identity,
            model_generation=str(self.adapter.model_generation),
            metrics=metric_snapshot["records"],
            metrics_budget=metric_snapshot,
        )
        return result
