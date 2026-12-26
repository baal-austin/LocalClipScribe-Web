"""Windows supervisor launch primitive. No worker interface or resource discovery."""

import ctypes as c
import subprocess
import time
from ctypes import wintypes as w
from pathlib import Path

from .quarantine_recovery import RecoveryDenied
from .recovery_supervisor import SupervisedLaunch
from .winpipe import Peer, current_sid, declare, image_digest


class Startup(c.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("reserved", w.LPWSTR),
        ("desktop", w.LPWSTR),
        ("title", w.LPWSTR),
        ("options", w.DWORD * 8),
        ("show", w.WORD),
        ("reserved_size", w.WORD),
        ("reserved_data", w.LPVOID),
        ("stdin", w.HANDLE),
        ("stdout", w.HANDLE),
        ("stderr", w.HANDLE),
        ("attributes", w.LPVOID),
    ]


class Process(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class SuspendedJob(SupervisedLaunch):
    """Assign at CreateProcess time so even a supervisor crash cannot lose the child."""

    def __init__(self, installation, generation):
        self.info = Process()
        self.launcher = None
        self.console = None
        self.console_digest = None
        self.used = False
        super().__init__(installation, generation)

    def launch(self, *args, **kwargs):
        raise RecoveryDenied("SUSPENDED_REGISTRATION_REQUIRED")

    def prepare_suspended(self, argv, env):
        if self.used or not self.handle or not Path(argv[0]).is_absolute():
            raise RecoveryDenied("LAUNCH_POLICY")
        self.used = True
        k = self.api
        init = declare(
            k,
            "InitializeProcThreadAttributeList",
            [w.LPVOID, w.DWORD, w.DWORD, c.POINTER(c.c_size_t)],
        )
        update = declare(
            k,
            "UpdateProcThreadAttribute",
            [w.LPVOID, w.DWORD, c.c_size_t, w.LPVOID, c.c_size_t, w.LPVOID, w.LPVOID],
        )
        delete = declare(k, "DeleteProcThreadAttributeList", [w.LPVOID], None)
        create = declare(
            k,
            "CreateProcessW",
            [
                w.LPCWSTR,
                w.LPWSTR,
                w.LPVOID,
                w.LPVOID,
                w.BOOL,
                w.DWORD,
                w.LPVOID,
                w.LPCWSTR,
                c.POINTER(Startup),
                c.POINTER(Process),
            ],
        )
        size = c.c_size_t()
        init(None, 1, 0, c.byref(size))
        buf = c.create_string_buffer(size.value)
        if not init(buf, 1, 0, c.byref(size)):
            raise c.WinError(c.get_last_error())
        try:
            job = w.HANDLE(self.handle)
            # PROC_THREAD_ATTRIBUTE_JOB_LIST. No fallback to post-creation assignment.
            if not update(buf, 0, 0x2000D, c.byref(job), c.sizeof(job), None, None):
                raise c.WinError(c.get_last_error())
            start = Startup()
            start.size = c.sizeof(start)
            start.attributes = c.addressof(buf)
            line = c.create_unicode_buffer(subprocess.list2cmdline(argv))
            block = c.create_unicode_buffer(
                "\0".join(f"{key}={env[key]}" for key in sorted(env, key=str.casefold)) + "\0"
            )
            flags = 4 | 0x80000 | 0x400 | 0x08000000
            if not create(
                argv[0],
                line,
                None,
                None,
                False,
                flags,
                block,
                None,
                c.byref(start),
                c.byref(self.info),
            ):
                raise c.WinError(c.get_last_error())
        finally:
            delete(buf)
        self.launcher = Peer(self.info.pid)
        self.check_member(self.launcher)
        return self.launcher

    def check_member(self, peer):
        inside = w.BOOL()
        if not (
            peer.alive()
            and self.api.IsProcessInJob(peer.handle, self.handle, c.byref(inside))
            and inside.value
        ):
            raise RecoveryDenied("JOB_PEER_MISMATCH")

    def _members(self):

        class Members(c.Structure):
            _fields_ = [("assigned", w.DWORD), ("listed", w.DWORD), ("pids", c.c_size_t * 16)]

        current = Members()
        query = declare(
            self.api, "QueryInformationJobObject", [w.HANDLE, c.c_int, w.LPVOID, w.DWORD, w.LPVOID]
        )
        if not (
            query(self.handle, 3, c.byref(current), c.sizeof(current), None)
            and current.assigned == current.listed <= len(current.pids)
        ):
            raise RecoveryDenied("TREE_INVENTORY_UNCONFIRMED")
        return set(current.pids[: current.listed])

    def pin_console(self, actor, expected_digest):
        """CREATE_NO_WINDOW may attach a hidden console host after resume."""
        others = self._members() - {self.launcher.pid, actor.pid}
        if not others:
            return None
        if len(others) != 1 or self.console:
            raise RecoveryDenied("UNEXPECTED_BOOTSTRAP_TREE")
        self.console = Peer(others.pop())
        self.check_member(self.console)
        system = c.create_unicode_buffer(32768)
        size = declare(self.api, "GetSystemDirectoryW", [w.LPWSTR, w.UINT], w.UINT)(
            system, len(system)
        )
        if not 0 < size < len(system) or self.console.sid != current_sid():
            raise RecoveryDenied("CONSOLE_IDENTITY")
        path = Path(system.value) / "conhost.exe"
        if Path(self.console.image()) != path or image_digest(path) != expected_digest:
            raise RecoveryDenied("CONSOLE_IMAGE")
        self.console_digest = expected_digest
        return {**self.console.record(), "sha256": expected_digest}

    def check_tree(self, *peers):
        if self.console:
            peers = (*peers, self.console)
            if image_digest(self.console.image()) != self.console_digest:
                raise RecoveryDenied("CONSOLE_IMAGE")
        if self._members() != {peer.pid for peer in peers}:
            raise RecoveryDenied("UNEXPECTED_BOOTSTRAP_TREE")
        for peer in peers:
            self.check_member(peer)

    def resume(self, verify_registration):
        if not self.info.thread or not self.launcher:
            raise RecoveryDenied("NO_SUSPENDED_LAUNCHER")
        self.check_tree(self.launcher)
        if verify_registration(self.launcher.record()) is not True:
            raise RecoveryDenied("NO_DURABLE_REGISTRATION")
        resume = declare(self.api, "ResumeThread", [w.HANDLE], w.DWORD)
        thread, self.info.thread = self.info.thread, None
        try:
            if resume(thread) != 1:
                raise RecoveryDenied("RESUME_UNCONFIRMED")
        finally:
            self.api.CloseHandle(thread)

    def drain(self, timeout=4):
        """Only the owned job, never a process looked up by a persisted PID."""
        terminate = declare(self.api, "TerminateJobObject", [w.HANDLE, w.UINT])
        query = declare(
            self.api, "QueryInformationJobObject", [w.HANDLE, c.c_int, w.LPVOID, w.DWORD, w.LPVOID]
        )
        if not terminate(self.handle, 91):
            raise RecoveryDenied("TREE_TERMINATION_FAILED")
        end = time.monotonic() + timeout

        # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        class Counts(c.Structure):
            _fields_ = [
                ("times", c.c_longlong * 4),
                ("faults", w.DWORD),
                ("total", w.DWORD),
                ("active", w.DWORD),
                ("terminated", w.DWORD),
            ]

        counts = Counts()
        while time.monotonic() < end:
            if not query(self.handle, 1, c.byref(counts), c.sizeof(counts), None):
                break
            if not counts.active and (
                not self.info.process
                or self.api.WaitForSingleObject(w.HANDLE(self.info.process), 0) == 0
            ):
                return
            time.sleep(0.02)
        raise RecoveryDenied("TREE_EXIT_UNCONFIRMED")

    def close(self):
        if self.console:
            self.console.close()
        if self.launcher:
            self.launcher.close()
        for key in ("thread", "process"):
            handle = getattr(self.info, key)
            if handle:
                self.api.CloseHandle(handle)
                setattr(self.info, key, None)
        super().close()
