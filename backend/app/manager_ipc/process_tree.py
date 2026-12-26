"""Native whole-Job termination and pinned-process exit proof; no CUDA assumptions."""

import ctypes
import time
from ctypes import wintypes as w

from .fake_resource import CleanupUnconfirmed


def terminate_tree(job, peer, timeout=10):
    class Accounting(ctypes.Structure):
        _fields_ = [(n, ctypes.c_longlong) for n in ("a", "b", "c", "d")] + [
            (n, w.DWORD) for n in ("faults", "total", "active", "terminated")
        ]

    api = job.api
    api.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
    api.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, w.LPVOID]
    if not api.TerminateJobObject(job.handle, 1):
        raise CleanupUnconfirmed("CUDA_JOB_TERMINATION_UNCONFIRMED")
    end = time.monotonic() + timeout
    while True:
        info = Accounting()
        if not api.QueryInformationJobObject(
            job.handle, 1, ctypes.byref(info), ctypes.sizeof(info), None
        ):
            raise CleanupUnconfirmed("CUDA_JOB_QUERY_UNCONFIRMED")
        if info.active == 0 and (peer is None or not peer.alive()):
            return 0
        if time.monotonic() >= end:
            raise CleanupUnconfirmed("CUDA_JOB_EXIT_UNCONFIRMED")
        time.sleep(0.02)
