"""CPU-only laboratory adapter. Not a selectable ASR provider or production backend."""

import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes as w
from uuid import uuid4

from app.services.transcription.paraformer_session import WindowsTaskJob

from .winpipe import Peer


class CleanupUnconfirmed(RuntimeError):
    pass


class FakeResourceAdapter:
    TEST_MARKER = "LCS_C104_CPU_FAKE_ONLY"

    def __init__(
        self, *, laboratory_ack, init_fail=False, cleanup_fail=False, cleanup_timeout=False, load_seconds=0, load_timeout=190, reload_seconds=None
    ):
        if laboratory_ack != self.TEST_MARKER or os.name != "nt":
            raise ValueError("explicit Windows CPU laboratory acknowledgement required")
        self.init_fail, self.cleanup_fail = init_fail, cleanup_fail
        self.cleanup_timeout = cleanup_timeout
        self.job = self.process = None
        self.peer = self.marker = None
        self.loads = 0
        self.load_seconds = load_seconds
        self.reload_seconds = reload_seconds
        self.load_timeout = load_timeout
        self.stop_loading = __import__("threading").Event()

    def initialize(self, protection):
        if self.init_fail:
            raise RuntimeError("FAKE_INIT_FAILED")
        if self.job is not None:
            raise RuntimeError("RESOURCE_ALREADY_LOADED")
        self.job = WindowsTaskJob()
        try:
            self.marker = protection.device.path.with_name("fake-ready-" + uuid4().hex)
            # Only a private readiness marker; no model/media/network/user payload.
            self.process = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    (
                        "import json,os,sys,time; from pathlib import Path; "
                        "p=Path(sys.argv[1]); t=p.with_suffix('.tmp'); "
                        "t.write_text(json.dumps({'pid':os.getpid()})); os.replace(t,p); time.sleep(3600)"
                    ),
                    str(self.marker),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=4 | 0x08000000,
                **protection.child_options(),
            )
            self.job.assign(self.process.pid, self.process.pid)
            api = self.job.api
            handle = api.OpenProcess(0x0800, False, self.process.pid)
            if not handle:
                raise OSError("resume handle unavailable")
            try:
                nt = ctypes.WinDLL("ntdll")
                nt.NtResumeProcess.argtypes = [w.HANDLE]
                if nt.NtResumeProcess(handle) != 0:
                    raise OSError("cannot resume fake resource")
            finally:
                api.CloseHandle(handle)
            deadline = time.monotonic() + 3
            while not self.marker.exists():
                if self.process.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("FAKE_READY_TIMEOUT")
                time.sleep(0.01)
            actual_pid = json.loads(self.marker.read_text())["pid"]
            self.job.assign(self.process.pid, actual_pid)
            self.peer = Peer(actual_pid)
            if not self.peer.alive():
                raise RuntimeError("FAKE_READY_PROCESS_EXITED")
            started = time.monotonic()
            end = started + (self.reload_seconds if self.loads and self.reload_seconds is not None else self.load_seconds)
            while time.monotonic() < end:
                protection.checkpoint()
                if time.monotonic() - started >= self.load_timeout:
                    raise TimeoutError("CPU_LOAD_TIMEOUT")
                if self.stop_loading.wait(min(0.05, max(0, end-time.monotonic()))):
                    raise RuntimeError("CPU_LOAD_INTERRUPTED")
            self.loads += 1
        except BaseException:
            self.close()
            raise

    def alive(self):
        return (
            self.process is not None
            and self.process.poll() is None
            and self.peer is not None
            and self.peer.alive()
        )

    def close(self, timeout=2):
        if self.cleanup_fail and self.job is not None:
            raise CleanupUnconfirmed("FAKE_CLEANUP_UNCONFIRMED")
        if self.job is None:
            return

        class Accounting(ctypes.Structure):
            _fields_ = [
                (n, ctypes.c_longlong)
                for n in (
                    "TotalUserTime",
                    "TotalKernelTime",
                    "ThisPeriodTotalUserTime",
                    "ThisPeriodTotalKernelTime",
                )
            ] + [
                (n, w.DWORD)
                for n in (
                    "TotalPageFaultCount",
                    "TotalProcesses",
                    "ActiveProcesses",
                    "TotalTerminatedProcesses",
                )
            ]

        api = self.job.api
        api.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
        api.QueryInformationJobObject.argtypes = [
            w.HANDLE,
            ctypes.c_int,
            w.LPVOID,
            w.DWORD,
            w.LPVOID,
        ]
        if not self.cleanup_timeout and not api.TerminateJobObject(self.job.handle, 1):
            raise CleanupUnconfirmed("JOB_TERMINATION_UNCONFIRMED")
        end = time.monotonic() + (min(0.15, timeout) if self.cleanup_timeout else timeout)
        while True:
            info = Accounting()
            if not api.QueryInformationJobObject(
                self.job.handle, 1, ctypes.byref(info), ctypes.sizeof(info), None
            ):
                raise CleanupUnconfirmed("JOB_QUERY_UNCONFIRMED")
            if info.ActiveProcesses == 0:
                break
            if time.monotonic() >= end:
                raise CleanupUnconfirmed("JOB_EXIT_TIMEOUT")
            time.sleep(0.01)
        if self.process:
            self.process.wait(timeout=max(0.1, end - time.monotonic()))
        if self.peer:
            while self.peer.alive():
                if time.monotonic() >= end:
                    raise CleanupUnconfirmed("FAKE_PEER_STILL_ALIVE")
                time.sleep(0.01)
            self.peer.close()
            self.peer = None
        self.job.close()
        self.job = self.process = None
        if self.marker:
            self.marker.unlink(missing_ok=True)
