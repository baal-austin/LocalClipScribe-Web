"""Windows overlapped Named Pipe transport and native process/token identities."""

import ctypes
import os
import threading
import time
from ctypes import wintypes as w
from pathlib import Path
from uuid import UUID

from .protocol import Rejected

if os.name != "nt":
    raise RuntimeError("lcs-manager-v2 requires Windows")
K = ctypes.WinDLL("kernel32", use_last_error=True)
A = ctypes.WinDLL("advapi32", use_last_error=True)


PIPE_CLIENT_ACCESS = 0x0012008B  # read/write data; no FILE_CREATE_PIPE_INSTANCE


class Security(ctypes.Structure):
    _fields_ = [("length", w.DWORD), ("descriptor", w.LPVOID), ("inherit", w.BOOL)]


class Overlap(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", w.DWORD),
        ("OffsetHigh", w.DWORD),
        ("hEvent", w.HANDLE),
    ]


class AclSize(ctypes.Structure):
    _fields_ = [("count", w.DWORD), ("used", w.DWORD), ("free", w.DWORD)]


def declare(lib, name, args, result=w.BOOL):
    f = getattr(lib, name)
    f.argtypes = args
    f.restype = result
    return f


declare(K, "CloseHandle", [w.HANDLE])
declare(K, "LocalFree", [w.LPVOID], w.LPVOID)
declare(K, "OpenProcess", [w.DWORD, w.BOOL, w.DWORD], w.HANDLE)
declare(K, "GetCurrentProcess", [], w.HANDLE)
declare(K, "GetProcessTimes", [w.HANDLE, *([ctypes.POINTER(w.FILETIME)] * 4)])
declare(A, "OpenProcessToken", [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)])
declare(
    A, "GetTokenInformation", [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD)]
)
declare(A, "ConvertSidToStringSidW", [w.LPVOID, ctypes.POINTER(w.LPWSTR)])
declare(
    A,
    "ConvertStringSecurityDescriptorToSecurityDescriptorW",
    [w.LPCWSTR, w.DWORD, ctypes.POINTER(w.LPVOID), ctypes.POINTER(w.DWORD)],
)
declare(
    A,
    "GetSecurityInfo",
    [
        w.HANDLE,
        ctypes.c_int,
        w.DWORD,
        ctypes.POINTER(w.LPVOID),
        ctypes.POINTER(w.LPVOID),
        ctypes.POINTER(w.LPVOID),
        ctypes.POINTER(w.LPVOID),
        ctypes.POINTER(w.LPVOID),
    ],
    w.DWORD,
)
declare(
    A, "GetSecurityDescriptorControl", [w.LPVOID, ctypes.POINTER(w.WORD), ctypes.POINTER(w.DWORD)]
)
declare(A, "GetAclInformation", [w.LPVOID, w.LPVOID, w.DWORD, ctypes.c_int])
declare(A, "GetAce", [w.LPVOID, w.DWORD, ctypes.POINTER(w.LPVOID)])
declare(
    K,
    "CreateNamedPipeW",
    [w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.LPVOID],
    w.HANDLE,
)
declare(
    K, "CreateFileW", [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE], w.HANDLE
)
declare(K, "ConnectNamedPipe", [w.HANDLE, ctypes.POINTER(Overlap)])
declare(K, "DisconnectNamedPipe", [w.HANDLE])
declare(K, "CancelIoEx", [w.HANDLE, ctypes.POINTER(Overlap)])
declare(K, "CreateEventW", [w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR], w.HANDLE)
declare(K, "WaitForSingleObject", [w.HANDLE, w.DWORD], w.DWORD)
declare(
    K, "GetOverlappedResult", [w.HANDLE, ctypes.POINTER(Overlap), ctypes.POINTER(w.DWORD), w.BOOL]
)
declare(
    K, "ReadFile", [w.HANDLE, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.POINTER(Overlap)]
)
declare(
    K, "WriteFile", [w.HANDLE, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.POINTER(Overlap)]
)
declare(
    K, "PeekNamedPipe", [w.HANDLE, w.LPVOID, w.DWORD, w.LPVOID, ctypes.POINTER(w.DWORD), w.LPVOID]
)
declare(K, "GetNamedPipeClientProcessId", [w.HANDLE, ctypes.POINTER(w.ULONG)])
declare(K, "GetNamedPipeServerProcessId", [w.HANDLE, ctypes.POINTER(w.ULONG)])
declare(K, "GetFileSizeEx", [w.HANDLE, ctypes.POINTER(ctypes.c_longlong)])
declare(K, "GetFileAttributesW", [w.LPCWSTR], w.DWORD)


def sid_string(pointer):
    out = w.LPWSTR()
    if not A.ConvertSidToStringSidW(pointer, ctypes.byref(out)):
        raise Rejected("SID")
    try:
        return out.value
    finally:
        K.LocalFree(out)


def token_sid(process):
    token = w.HANDLE()
    size = w.DWORD()
    if not A.OpenProcessToken(process, 8, ctypes.byref(token)):
        raise Rejected("TOKEN")
    try:
        A.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
        if not 0 < size.value <= 65536:
            raise Rejected("TOKEN")
        data = ctypes.create_string_buffer(size.value)
        if not A.GetTokenInformation(token, 1, data, size, ctypes.byref(size)):
            raise Rejected("TOKEN")
        return sid_string(ctypes.cast(data, ctypes.POINTER(w.LPVOID))[0])
    finally:
        K.CloseHandle(token)


def current_sid():
    return token_sid(K.GetCurrentProcess())


def checked_sids(values):
    import re

    values = set(values)
    if not values or len(values) > 8:
        raise Rejected("SID_POLICY")
    for sid in values:
        if not re.fullmatch(r"S-1-(?:\d+-){1,15}\d+", sid) or sid in {
            "S-1-1-0",
            "S-1-5-7",
            "S-1-5-11",
            "S-1-5-4",
            "S-1-5-32-545",
            "S-1-5-32-544",
            "S-1-3-0",
            "S-1-3-4",
        }:
            raise Rejected("SID_POLICY")
    return values


class Descriptor:
    def __init__(self, server_sid, workers, read_only_workers=False, directory=False):
        workers = checked_sids(workers)
        checked_sids([server_sid])
        self.pointer = w.LPVOID()
        rights = {
            sid: ("GRGX" if directory else "GR") if read_only_workers else "0x0012008B"
            for sid in workers
        }
        rights[server_sid] = "GA"
        rights["S-1-5-18"] = "GA"
        self.allowed = set(rights)
        self.server_sid = server_sid
        sddl = "D:P" + "".join(
            "(A;;" + right + ";;;" + sid + ")" for sid, right in sorted(rights.items())
        )
        if not A.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(self.pointer), None
        ):
            raise Rejected("DACL")
        self.attributes = Security(ctypes.sizeof(Security), self.pointer, False)

    def close(self):
        if self.pointer:
            K.LocalFree(self.pointer)
            self.pointer = None


def validate_acl(handle, allowed, owners=None, client_mask=None):
    descriptor = w.LPVOID()
    owner = w.LPVOID()
    acl = w.LPVOID()
    error = A.GetSecurityInfo(
        handle, 1, 5, ctypes.byref(owner), None, ctypes.byref(acl), None, ctypes.byref(descriptor)
    )
    if error:
        raise Rejected("DACL")
    try:
        control = w.WORD()
        revision = w.DWORD()
        if (
            not A.GetSecurityDescriptorControl(
                descriptor, ctypes.byref(control), ctypes.byref(revision)
            )
            or not control.value & 0x1000
            or not acl
        ):
            raise Rejected("DACL")
        if sid_string(owner) not in (set(owners) if owners is not None else allowed):
            raise Rejected("DACL_OWNER")
        info = AclSize()
        if (
            not A.GetAclInformation(acl, ctypes.byref(info), ctypes.sizeof(info), 2)
            or not 1 <= info.count <= 10
        ):
            raise Rejected("DACL")
        seen = set()
        for index in range(info.count):
            ace = w.LPVOID()
            if not A.GetAce(acl, index, ctypes.byref(ace)):
                raise Rejected("DACL")
            if ctypes.cast(ace, ctypes.POINTER(ctypes.c_ubyte))[0] != 0:
                raise Rejected("DACL_ACE")
            sid = sid_string(ace.value + 8)
            if sid not in allowed:
                raise Rejected("DACL_PRINCIPAL")
            if client_mask is not None and sid not in set(owners or ()) | {"S-1-5-18"}:
                mask = ctypes.cast(ace, ctypes.POINTER(w.DWORD))[1]
                for bit, rights in (
                    (0x10000000, 0x1F01FF),
                    (0x80000000, 0x120089),
                    (0x40000000, 0x120116),
                    (0x20000000, 0x1200A0),
                ):
                    if mask & bit:
                        mask = (mask & ~bit) | rights
                if mask & ~client_mask:
                    raise Rejected("DACL_PERMISSIONS")
            seen.add(sid)
        return seen
    finally:
        K.LocalFree(descriptor)


declare(K, "QueryFullProcessImageNameW", [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)])


def image_digest(path):
    import hashlib

    path = Path(path).resolve(strict=True)
    if not path.is_file() or path.stat().st_size > 512 * 1024 * 1024:
        raise Rejected("IMAGE_FILE")
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def checked_images(values):
    import re

    if not isinstance(values, list) or not 1 <= len(values) <= 8:
        raise Rejected("IMAGE_POLICY")
    out = {}
    for item in values:
        if (
            not isinstance(item, dict)
            or set(item) != {"path", "sha256"}
            or not isinstance(item["path"], str)
            or not Path(item["path"]).is_absolute()
            or item["path"].startswith("\\\\")
            or not isinstance(item["sha256"], str)
            or not re.fullmatch("[0-9a-f]{64}", item["sha256"])
        ):
            raise Rejected("IMAGE_POLICY")
        out[str(Path(item["path"]).resolve()).casefold()] = item["sha256"]
    return out


class Peer:
    def __init__(self, pid):
        self.lock = threading.Lock()
        self.pid = int(pid)
        self.handle = K.OpenProcess(0x101000, False, pid)
        if not self.handle:
            raise Rejected("PEER_PID")
        try:
            self.sid = token_sid(self.handle)
            times = [w.FILETIME() for _ in range(4)]
            if not K.GetProcessTimes(self.handle, *(ctypes.byref(x) for x in times)):
                raise Rejected("PEER_CREATION")
            self.creation = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
            if not self.alive():
                raise Rejected("PEER_EXITED")
        except BaseException:
            self.close()
            raise

    def image(self):
        size = w.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not K.QueryFullProcessImageNameW(self.handle, 0, buffer, ctypes.byref(size)):
            raise Rejected("PEER_IMAGE")
        if buffer.value.startswith("\\\\"):
            raise Rejected("PEER_IMAGE")
        return str(Path(buffer.value).resolve())

    def verify_image(self, images):
        path = self.image()
        expected = images.get(path.casefold())
        if expected is None or image_digest(path) != expected:
            raise Rejected("PEER_IMAGE")

    def alive(self):
        with self.lock:
            return bool(self.handle) and K.WaitForSingleObject(self.handle, 0) == 258

    def close(self):
        with self.lock:
            if self.handle:
                K.CloseHandle(self.handle)
                self.handle = None

    def record(self):
        return {"pid": self.pid, "creation": self.creation, "sid": self.sid}


def address(installation):
    return r"\\.\pipe\lcs-manager-v2-" + str(UUID(str(installation)))


class Pipe:
    endpoint = staticmethod(address)

    def __init__(self, handle):
        self.handle = handle
        self.condition = threading.Condition()
        self.active_io = 0
        self.closing = False

    @classmethod
    def server(cls, installation, descriptor, instances, first=False):
        h = K.CreateNamedPipeW(
            cls.endpoint(installation),
            3 | 0x40000000 | (0x80000 if first else 0),
            8,
            instances,
            65536,
            65536,
            1000,
            ctypes.byref(descriptor.attributes),
        )
        if h == w.HANDLE(-1).value:
            raise Rejected("PIPE_BIND")
        pipe = cls(h)
        try:
            validate_acl(h, descriptor.allowed, [descriptor.server_sid], PIPE_CLIENT_ACCESS)
        except BaseException:
            pipe.close()
            raise
        return pipe

    @classmethod
    def client(cls, installation, timeout):
        end = time.monotonic() + timeout
        while True:
            h = K.CreateFileW(
                cls.endpoint(installation), 0xC0000000, 0, None, 3, 0x40000000 | 0x00100000, None
            )
            if h != w.HANDLE(-1).value:
                return cls(h)
            if ctypes.get_last_error() not in (2, 231):
                raise Rejected("PIPE_ACCESS")
            if time.monotonic() >= end:
                raise Rejected("CONNECT_TIMEOUT")
            time.sleep(0.01)

    def io(self, kind, buffer, size, deadline):
        with self.condition:
            if self.closing or not self.handle:
                raise Rejected("DISCONNECTED")
            self.active_io += 1
        try:
            return self._io(kind, buffer, size, deadline)
        finally:
            with self.condition:
                self.active_io -= 1
                self.condition.notify_all()

    def _io(self, kind, buffer, size, deadline):
        overlap = Overlap()
        overlap.hEvent = K.CreateEventW(None, True, False, None)
        if not overlap.hEvent:
            raise Rejected("IO_EVENT")
        transferred = w.DWORD()
        try:
            if kind == "connect":
                ok = K.ConnectNamedPipe(self.handle, ctypes.byref(overlap))
            else:
                ok = getattr(K, "ReadFile" if kind == "read" else "WriteFile")(
                    self.handle, buffer, size, ctypes.byref(transferred), ctypes.byref(overlap)
                )
            if not ok:
                error = ctypes.get_last_error()
                if kind == "connect" and error == 535:
                    return 0
                if error != 997:
                    raise Rejected("DISCONNECTED")
                while True:
                    remaining = max(0, int((deadline - time.monotonic()) * 1000))
                    waited = K.WaitForSingleObject(overlap.hEvent, min(remaining, 30000))
                    # A polling slice expiring is not the caller's absolute deadline.
                    if waited == 258 and time.monotonic() < deadline:
                        continue
                    break
                if waited != 0:
                    K.CancelIoEx(self.handle, ctypes.byref(overlap))
                    # Keep buffer/OVERLAPPED alive until cancellation completes.
                    K.GetOverlappedResult(
                        self.handle, ctypes.byref(overlap), ctypes.byref(transferred), True
                    )
                    raise Rejected("IO_TIMEOUT")
                if not K.GetOverlappedResult(
                    self.handle, ctypes.byref(overlap), ctypes.byref(transferred), False
                ):
                    raise Rejected("DISCONNECTED")
            return transferred.value
        finally:
            K.CloseHandle(overlap.hEvent)

    def connect(self, deadline):
        self.io("connect", None, 0, deadline)

    def peer(self, server_side):
        pid = w.ULONG()
        api = K.GetNamedPipeClientProcessId if server_side else K.GetNamedPipeServerProcessId
        if not api(self.handle, ctypes.byref(pid)):
            raise Rejected("PEER_PID")
        return Peer(pid.value)

    def read_exact(self, size, deadline):
        if not 0 <= size <= 65536 + 128:
            raise Rejected("OVERSIZE")
        pieces = []
        remaining = size
        while remaining:
            buffer = ctypes.create_string_buffer(remaining)
            count = self.io("read", buffer, remaining, deadline)
            if not count:
                raise Rejected("INCOMPLETE")
            pieces.append(buffer.raw[:count])
            remaining -= count
        return b"".join(pieces)

    def write(self, data, timeout=2):
        if len(data) > 65536 + 128:
            raise Rejected("OVERSIZE")
        end = time.monotonic() + timeout
        offset = 0
        while offset < len(data):
            block = data[offset:]
            buffer = ctypes.create_string_buffer(block)
            count = self.io("write", buffer, len(block), end)
            if not count:
                raise Rejected("DISCONNECTED")
            offset += count

    def available(self):
        count = w.DWORD()
        if not K.PeekNamedPipe(self.handle, None, 0, None, ctypes.byref(count), None):
            raise Rejected("DISCONNECTED")
        return count.value

    def disconnect(self):
        if self.handle:
            K.DisconnectNamedPipe(self.handle)

    def close(self):
        with self.condition:
            if not self.handle:
                return
            self.closing = True
            K.CancelIoEx(self.handle, None)
            end = time.monotonic() + 3
            while self.active_io:
                left = end - time.monotonic()
                if left <= 0:
                    raise Rejected("IO_CLEANUP_TIMEOUT")
                self.condition.wait(left)
            K.CloseHandle(self.handle)
            self.handle = None


declare(K, "CreateDirectoryW", [w.LPCWSTR, w.LPVOID])
declare(K, "FlushFileBuffers", [w.HANDLE])


def directory_handle(path, allowed, owners):
    path = Path(path).absolute()
    if str(path).startswith("\\\\"):
        raise Rejected("KEY_PATH")
    for parent in [path, *path.parents]:
        attrs = K.GetFileAttributesW(str(parent))
        if attrs == 0xFFFFFFFF or attrs & 0x400:
            raise Rejected("KEY_PATH")
    handle = K.CreateFileW(str(path), 0x20080, 3, None, 3, 0x02200000, None)
    if handle == w.HANDLE(-1).value:
        raise Rejected("KEY_DIRECTORY")
    try:
        validate_acl(handle, allowed, owners)
    except BaseException:
        K.CloseHandle(handle)
        raise
    return handle


def create_key_file(path, data, server_sid, workers):
    descriptor = Descriptor(server_sid, workers, True)
    directory = Descriptor(server_sid, workers, True, directory=True)
    path = Path(path).absolute()
    parent_handle = None
    try:
        if (
            not path.parent.exists()
            and not K.CreateDirectoryW(str(path.parent), ctypes.byref(directory.attributes))
            and ctypes.get_last_error() != 183
        ):
            raise Rejected("KEY_DIRECTORY")
        parent_handle = directory_handle(path.parent, descriptor.allowed, [server_sid])
        h = K.CreateFileW(
            str(path),
            0x40000000 | 0x20000,
            0,
            ctypes.byref(descriptor.attributes),
            1,
            0x00200080,
            None,
        )
        if h == w.HANDLE(-1).value:
            raise Rejected("KEY_CREATE")
        try:
            validate_acl(h, descriptor.allowed)
            raw = ctypes.create_string_buffer(data)
            written = w.DWORD()
            if (
                len(data) > 4096
                or not K.WriteFile(h, raw, len(data), ctypes.byref(written), None)
                or written.value != len(data)
            ):
                raise Rejected("KEY_WRITE")
            if not K.FlushFileBuffers(h):
                raise Rejected("KEY_FLUSH")
        finally:
            K.CloseHandle(h)
    finally:
        if parent_handle:
            K.CloseHandle(parent_handle)
        directory.close()
        descriptor.close()


def read_key_file(path, allowed, owners=None):
    path = Path(path).absolute()
    if str(path).startswith("\\\\"):
        raise Rejected("KEY_PATH")
    attrs = K.GetFileAttributesW(str(path))
    if attrs == 0xFFFFFFFF or attrs & 0x400:
        raise Rejected("KEY_PATH")
    parent_handle = directory_handle(path.parent, set(allowed) | {"S-1-5-18"}, owners)
    h = K.CreateFileW(str(path), 0x80000000 | 0x20000, 1, None, 3, 0x00200080, None)
    if h == w.HANDLE(-1).value:
        K.CloseHandle(parent_handle)
        raise Rejected("KEY_ACCESS")
    try:
        validate_acl(h, set(allowed) | {"S-1-5-18"}, owners)
        size = ctypes.c_longlong()
        if not K.GetFileSizeEx(h, ctypes.byref(size)) or not 0 < size.value <= 4096:
            raise Rejected("KEY_SIZE")
        data = ctypes.create_string_buffer(size.value)
        count = w.DWORD()
        if (
            not K.ReadFile(h, data, size.value, ctypes.byref(count), None)
            or count.value != size.value
        ):
            raise Rejected("KEY_READ")
        return data.raw
    finally:
        K.CloseHandle(h)
        K.CloseHandle(parent_handle)
