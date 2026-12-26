"""Trusted supervisor primitive for NEW recovery-capable installations only.

No model implementation, GPU probe, HTTP or Worker IPC entry point. Commands
come from trusted service configuration; never from inference request payloads.
"""

import ctypes
import subprocess
from ctypes import wintypes as w

from app.services.transcription.paraformer_session import WindowsTaskJob

from .quarantine_recovery import RecoveryDenied
from .winpipe import Descriptor, Peer, current_sid


class SupervisedLaunch(WindowsTaskJob):
    def __init__(self, installation, generation):
        super().__init__()
        self.close()
        self.name = "Local\\lcs-recovery-" + str(installation) + "-" + str(generation)
        descriptor = Descriptor(current_sid(), [current_sid()])
        try:
            ctypes.set_last_error(0)
            self.handle = self.api.CreateJobObjectW(ctypes.byref(descriptor.attributes), self.name)
            if not self.handle or ctypes.get_last_error() == 183:
                self.close()
                raise RecoveryDenied("JOB_NAME_ALREADY_USED")
        finally:
            descriptor.close()

        class Basic(ctypes.Structure):
            _fields_ = [
                ("a", ctypes.c_longlong),
                ("b", ctypes.c_longlong),
                ("flags", w.DWORD),
                ("minimum", ctypes.c_size_t),
                ("maximum", ctypes.c_size_t),
                ("active", w.DWORD),
                ("affinity", ctypes.c_size_t),
                ("priority", w.DWORD),
                ("scheduling", w.DWORD),
            ]

        class Extended(ctypes.Structure):
            _fields_ = [
                ("basic", Basic),
                ("io", ctypes.c_ulonglong * 6),
                ("process_memory", ctypes.c_size_t),
                ("job_memory", ctypes.c_size_t),
                ("peak_process_memory", ctypes.c_size_t),
                ("peak_job_memory", ctypes.c_size_t),
            ]

        info = Extended()
        info.basic.flags = 0x2000  # kill-on-close, NO breakaway
        if not self.api.SetInformationJobObject(
            self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)
        ):
            self.close()
            raise RecoveryDenied("JOB_LIMITS_FAILED")
        self.child = None
        self.record = None

    def launch(self, argv, *, env=None):
        if self.child is not None:
            raise RecoveryDenied("LAUNCH_ONCE")
        child = subprocess.Popen(
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=4 | 0x08000000,
            close_fds=True,
        )
        self.child = child
        try:
            self.assign(child.pid, child.pid)
            peer = Peer(child.pid)
            try:
                self.record = peer.record()
            finally:
                peer.close()
            native = ctypes.WinDLL("ntdll")
            native.NtResumeProcess.argtypes = [w.HANDLE]
            if native.NtResumeProcess(int(child._handle)) != 0:
                raise RecoveryDenied("RESUME_FAILED")
        except BaseException:
            child.kill()
            child.wait(timeout=5)
            self.close()
            raise
        return child

    def wait(self, timeout):
        self.child.wait(timeout=timeout)
        return self.child.returncode
