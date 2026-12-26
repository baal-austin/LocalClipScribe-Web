"""Single-host GPU admission, independent from job leases.

Expiry never steals a live advisory/OS lock. Inherited exclusive handles keep
admission blocked while an orphan inference child is alive, even after DB loss.
"""

import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4


class AdmissionLost(RuntimeError):
    pass


def gpu_available():
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=uuid", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return result.returncode == 0 and bool(result.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return False


class DeviceHandle:
    """Never unlink this path: the inode/file object is the shared lock identity."""

    def __init__(self, path, *, read_only=False):
        self.read_only = read_only
        self.path = Path(path).resolve()
        self.handle = None
        self.fd = None

    def acquire(self, *, existing_only=False):
        existing_only = existing_only or self.read_only
        if not existing_only:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            api = ctypes.WinDLL("kernel32", use_last_error=True)
            api.CreateFileW.argtypes = [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.LPVOID,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.HANDLE,
            ]
            api.CreateFileW.restype = wintypes.HANDLE
            h = api.CreateFileW(
                str(self.path),
                0x80000000 if self.read_only else 0xC0000000,
                0,
                None,
                3 if existing_only else 4,
                0x00200080 if existing_only else 0x80,
                None,
            )
            if h == wintypes.HANDLE(-1).value:
                if ctypes.get_last_error() in (32, 33):
                    return False
                raise ctypes.WinError(ctypes.get_last_error())
            self.handle = h
        else:
            import fcntl

            self.fd = os.open(
                self.path, os.O_RDWR | (os.O_NOFOLLOW if existing_only else os.O_CREAT), 0o600
            )
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(self.fd)
                self.fd = None
                return False
        return True

    def child_options(self):
        if os.name == "nt":
            os.set_handle_inheritable(self.handle, True)
            info = subprocess.STARTUPINFO()
            info.lpAttributeList = {"handle_list": [self.handle]}
            return {"startupinfo": info, "close_fds": True}
        return {"pass_fds": (self.fd,)}

    def close(self):
        if self.handle is not None:
            import ctypes
            from ctypes import wintypes

            api = ctypes.WinDLL("kernel32", use_last_error=True)
            api.CloseHandle.argtypes = [wintypes.HANDLE]
            api.CloseHandle(self.handle)
            self.handle = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


class GpuAdmission:
    def __init__(self, connect, engine, *, ttl=30, probe=gpu_available, lock_path=None):
        if engine not in ("whisper", "paraformer") or ttl <= 0:
            raise ValueError("invalid GPU admission configuration")
        self.connect, self.engine, self.ttl, self.probe = connect, engine, ttl, probe
        self.owner = uuid4()
        # One machine-local resource for D1. Do not use engine-specific paths.
        self.device = DeviceHandle(
            lock_path or Path(tempfile.gettempdir()) / "localclipscribe-gpu0.lock"
        )
        self.db = None
        self.expires = 0
        self.next_heartbeat = 0

    def _check_retirement(self):
        from .mode_authority import retirement_fenced

        if retirement_fenced(self.device.path):
            from app.release.single_gpu import SingleRegistry

            registry = getattr(self, "successor", None)
            if type(registry) is not SingleRegistry:
                raise AdmissionLost("retirement fence")
            registry.check_gate(self)
        elif getattr(self, "successor", None) is not None:
            raise AdmissionLost("missing retirement record")

    def acquire(self):
        if self.db is not None:
            raise RuntimeError("admission already held")
        self._check_retirement()
        if not self.probe():
            return False
        try:
            self.db = self.connect()
            self.db.autocommit = True
            if not self.db.execute("SELECT pg_try_advisory_lock(1279476551,0)").fetchone()[0]:
                self.close()
                return False
            existing = self.db.execute(
                "SELECT lock_path,host FROM gpu_admission WHERE resource='gpu0'"
            ).fetchone()
            if existing and existing != (str(self.device.path), socket.gethostname()):
                raise ValueError(
                    "GPU lock path/host must match the registered single-device identity"
                )
            if not self.device.acquire():
                self.close()
                return False
            self._check_retirement()
            self.db.execute(
                """INSERT INTO gpu_admission(resource,owner,lock_path,host,backend_pid,engine,valid_until)
                VALUES ('gpu0',%s,%s,%s,pg_backend_pid(),%s,clock_timestamp()+%s*interval '1 second')
                ON CONFLICT(resource) DO UPDATE SET owner=EXCLUDED.owner,
                backend_pid=EXCLUDED.backend_pid,engine=EXCLUDED.engine,valid_until=EXCLUDED.valid_until""",
                (self.owner, str(self.device.path), socket.gethostname(), self.engine, self.ttl),
            )
            self.expires = time.monotonic() + self.ttl
            self.next_heartbeat = time.monotonic() + min(5, self.ttl / 3)
            return True
        except BaseException:
            self.close()
            raise

    def checkpoint(self):
        if self.db is None or time.monotonic() >= self.expires:
            raise AdmissionLost("GPU admission expired; no live lock stealing")
        if time.monotonic() < self.next_heartbeat:
            return
        try:
            row = self.db.execute(
                """UPDATE gpu_admission
                SET valid_until=clock_timestamp()+%s*interval '1 second'
                WHERE resource='gpu0' AND owner=%s AND backend_pid=pg_backend_pid()
                AND valid_until>clock_timestamp() RETURNING owner""",
                (self.ttl, self.owner),
            ).fetchone()
        except Exception as exc:
            raise AdmissionLost("GPU admission connection lost") from exc
        if row is None:
            raise AdmissionLost("GPU admission owner/expiry changed")
        self.expires = time.monotonic() + self.ttl
        self.next_heartbeat = time.monotonic() + min(5, self.ttl / 3)

    def child_options(self):
        self.checkpoint()
        return self.device.child_options()

    def release(self, owner):
        if owner != self.owner:
            return False
        self.close()
        return True

    def close(self):
        try:
            if self.db is not None:
                self.db.close()  # session lock cannot be unlocked by another session
        finally:
            self.db = None
            self.device.close()
