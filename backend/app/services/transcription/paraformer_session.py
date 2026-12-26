"""Task-scoped JSONL child lifecycle, independent from persistent ASR state."""

import asyncio
import ctypes
import json
import os
import signal
import subprocess
import time
from pathlib import Path
from uuid import uuid4

from app.core.provider_errors import ProviderError, ProviderErrorCode
from app.workers.resource_metrics import gpu_sample, record

PROTOCOL = "lcs-paraformer-jsonl-v1"
MAX_MESSAGE = 8 * 1024 * 1024


class WindowsTaskJob:
    """Kill-on-close handle is never inherited by the model process itself."""

    def __init__(self):
        self.handle = None
        if os.name != "nt":
            return
        from ctypes import wintypes as w

        class Basic(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", w.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", w.DWORD),
                ("SchedulingClass", w.DWORD),
            ]

        class IO(ctypes.Structure):
            _fields_ = [
                (n, ctypes.c_ulonglong)
                for n in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class Extended(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", Basic),
                ("IoInfo", IO),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]
        self.api.CreateJobObjectW.restype = w.HANDLE
        self.api.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
        self.api.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        self.api.IsProcessInJob.argtypes = [w.HANDLE, w.HANDLE, ctypes.POINTER(w.BOOL)]
        self.api.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        self.api.OpenProcess.restype = w.HANDLE
        self.api.CloseHandle.argtypes = [w.HANDLE]
        self.handle = self.api.CreateJobObjectW(None, None)
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000
        if not self.handle or not self.api.SetInformationJobObject(
            self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)
        ):
            self.close()
            raise OSError("cannot establish task process job")

    def assign(self, root, pid):
        if os.name != "nt":
            return
        from ctypes import wintypes as w

        class Entry(ctypes.Structure):
            _fields_ = [
                ("dwSize", w.DWORD),
                ("cntUsage", w.DWORD),
                ("th32ProcessID", w.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", w.DWORD),
                ("cntThreads", w.DWORD),
                ("th32ParentProcessID", w.DWORD),
                ("pcPriClassBase", w.LONG),
                ("dwFlags", w.DWORD),
                ("szExeFile", w.WCHAR * 260),
            ]

        self.api.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
        self.api.CreateToolhelp32Snapshot.restype = w.HANDLE
        self.api.Process32FirstW.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
        self.api.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
        snapshot = self.api.CreateToolhelp32Snapshot(2, 0)
        entry = Entry()
        entry.dwSize = ctypes.sizeof(entry)
        parents = {}
        ok = self.api.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            parents[entry.th32ProcessID] = entry.th32ParentProcessID
            ok = self.api.Process32NextW(snapshot, ctypes.byref(entry))
        self.api.CloseHandle(snapshot)
        node = pid
        seen = set()
        while node != root and node not in seen:
            seen.add(node)
            node = parents.get(node)
            if node is None:
                raise OSError("protocol PID is not a child")
        if node != root:
            raise OSError("protocol PID ancestry mismatch")
        for target in (pid,):
            h = self.api.OpenProcess(0x1101, False, target)
            if not h:
                raise OSError("cannot open model process")
            try:
                already = w.BOOL()
                if not self.api.IsProcessInJob(h, self.handle, ctypes.byref(already)):
                    raise ctypes.WinError(ctypes.get_last_error())
                if not already.value and not self.api.AssignProcessToJobObject(self.handle, h):
                    raise ctypes.WinError(ctypes.get_last_error())
            finally:
                self.api.CloseHandle(h)

    def close(self):
        if self.handle is not None:
            self.api.CloseHandle(self.handle)
            self.handle = None


class ParaformerSession:
    def __init__(self, python, script, root, ctx, *, init_timeout=120, request_timeout=600):
        self.python, self.script, self.root, self.ctx = python, Path(script), Path(root), ctx
        self.init_timeout, self.request_timeout = init_timeout, request_timeout
        self.process = None
        self.job = None
        self.stderr_task = None
        self.sample_task = None
        self.stderr_tail = b""
        self.samples = []
        self.started = None
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, typ, value, tb):
        await self.close(force=typ is not None)

    async def _poll(self, awaitable, timeout):
        task = asyncio.ensure_future(awaitable)
        deadline = min(self.ctx.deadline, time.monotonic() + timeout)
        try:
            while True:
                self.ctx.checkpoint()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ProviderError(ProviderErrorCode.DEADLINE_EXCEEDED)
                done, _ = await asyncio.wait({task}, timeout=min(0.2, remaining))
                if done:
                    return task.result()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _read(self, timeout):
        try:
            line = await self._poll(self.process.stdout.readline(), timeout)
        except (ValueError, UnicodeError, asyncio.LimitOverrunError):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT) from None
        if not line:
            raise ProviderError(ProviderErrorCode.TEMPORARY_FAILURE, retryable=True)
        if len(line) > MAX_MESSAGE or not line.endswith(b"\n"):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        try:
            result = json.loads(line)
        except (ValueError, UnicodeError):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT) from None
        if not isinstance(result, dict):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        return result

    async def _write(self, value):
        data = (json.dumps(value, ensure_ascii=True, allow_nan=False) + "\n").encode()
        if len(data) > 65536:
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        try:
            self.process.stdin.write(data)
            await self._poll(self.process.stdin.drain(), 10)
        except (OSError, ConnectionError):
            raise ProviderError(ProviderErrorCode.TEMPORARY_FAILURE, retryable=True) from None

    async def _stderr(self):
        while True:
            data = await self.process.stderr.read(65536)
            if not data:
                break
            self.stderr_tail = (self.stderr_tail + data)[-262144:]

    async def _sample(self):
        while True:
            sample = await asyncio.to_thread(gpu_sample)
            if sample:
                self.samples.append(sample)
            await asyncio.sleep(0.5)

    async def start(self):
        if self.process is not None:
            return
        self.ctx.checkpoint()
        self.started = time.monotonic()
        self.job = WindowsTaskJob()
        try:
            self.process = await asyncio.create_subprocess_exec(
                self.python,
                "-u",
                str(self.script),
                "--jsonl",
                "--chunk-root",
                str(self.root),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_MESSAGE + 1,
                **(self.ctx.gpu_guard.child_options() if self.ctx.gpu_guard else {}),
                **({"start_new_session": True} if os.name != "nt" else {}),
            )
            record("session_started", child_pid=self.process.pid, protocol=PROTOCOL)
            self.stderr_task = asyncio.create_task(self._stderr())
            if os.environ.get("LCS_RESOURCE_METRICS"):
                self.sample_task = asyncio.create_task(self._sample())
            hello = await self._read(10)
            if (
                hello.get("type") != "hello"
                or hello.get("protocol") != PROTOCOL
                or type(hello.get("pid")) is not int
            ):
                raise ProviderError(ProviderErrorCode.INVALID_RESULT)
            self.job.assign(self.process.pid, hello["pid"])
            await self._write({"type": "start", "protocol": PROTOCOL, "parent_pid": os.getpid()})
            ready = await self._read(self.init_timeout)
            if ready.get("type") == "init_error":
                raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
            if (
                ready.get("type") != "ready"
                or ready.get("protocol") != PROTOCOL
                or ready.get("device") != "cuda"
            ):
                raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
            record(
                "session_model_loaded",
                child_pid=self.process.pid,
                device="cuda",
                model_load_seconds=ready.get("model_load_seconds"),
                protocol=PROTOCOL,
            )
        except BaseException:
            await self.close(force=True)
            raise

    async def infer(self, chunk, index, hotwords=None):
        await self.start()
        self.ctx.checkpoint()
        request = str(uuid4())
        started = time.monotonic()
        await self._write(
            {
                "request_id": request,
                "chunk_path": str(chunk.path),
                "chunk_index": index,
                "expected_duration_ms": chunk.duration_ms,
                "inference_options": {"hotwords_path": str(hotwords) if hotwords else None},
            }
        )
        record("session_request", child_pid=self.process.pid, chunk_index=index, request_id=request)
        response = await self._read(self.request_timeout)
        self.ctx.checkpoint()
        if response.get("request_id") != request or type(response.get("success")) is not bool:
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        if not response["success"]:
            if response.get("error_code") == "MODEL_INIT_FAILED":
                raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        if response.get("error_code") is not None or not isinstance(
            response.get("structured_result"), list
        ):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        record(
            "session_result",
            child_pid=self.process.pid,
            chunk_index=index,
            request_id=request,
            seconds=time.monotonic() - started,
            inference_seconds=response.get("inference_seconds"),
        )
        return response["structured_result"]

    async def close(self, force=False):
        if self.closed:
            return
        self.closed = True
        try:
            if self.process is not None:
                if not force and self.process.returncode is None:
                    try:
                        self.process.stdin.write(b'{"type":"shutdown"}\n')
                        await asyncio.wait_for(self.process.stdin.drain(), 1)
                        await asyncio.wait_for(self.process.wait(), 8)
                    except (TimeoutError, OSError):
                        force = True
                if self.process.returncode is None:
                    if os.name == "nt":
                        self.job.close()
                        await asyncio.to_thread(
                            subprocess.run,
                            ["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=10,
                        )
                    else:
                        try:
                            os.killpg(self.process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    await asyncio.wait_for(self.process.wait(), 10)
                if self.stderr_task:
                    await asyncio.wait_for(self.stderr_task, 2)
                record(
                    "session_closed",
                    child_pid=self.process.pid,
                    returncode=self.process.returncode,
                    seconds=time.monotonic() - self.started,
                    gpu_total_sample_peak_mib=max((s[0] for s in self.samples), default=None),
                    gpu_util_sample_peak=max((s[1] for s in self.samples), default=None),
                )
        finally:
            if self.job:
                self.job.close()
            for task in (self.stderr_task, self.sample_task):
                if task and not task.done():
                    task.cancel()
            await asyncio.gather(
                *(t for t in (self.stderr_task, self.sample_task) if t), return_exceptions=True
            )
