"""Windows process-lifetime shared/exclusive mode lock, independent of PostgreSQL."""

import ctypes
import os
from ctypes import wintypes as w
from pathlib import Path


class NativeLifetime:
    def __init__(self, path, exclusive=False, *, existing_only=False, read_only=False):
        if os.name != "nt":
            raise OSError("Windows lifetime protection required")
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.handle = None
        self.process = None

        class Overlap(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.c_size_t),
                ("InternalHigh", ctypes.c_size_t),
                ("Offset", w.DWORD),
                ("OffsetHigh", w.DWORD),
                ("hEvent", w.HANDLE),
            ]

        class Info(ctypes.Structure):
            _fields_ = [
                ("attributes", w.DWORD),
                ("created", w.FILETIME),
                ("accessed", w.FILETIME),
                ("written", w.FILETIME),
                ("volume", w.DWORD),
                ("size_high", w.DWORD),
                ("size_low", w.DWORD),
                ("links", w.DWORD),
                ("index_high", w.DWORD),
                ("index_low", w.DWORD),
            ]

        class Security(ctypes.Structure):
            _fields_ = [("length", w.DWORD), ("descriptor", w.LPVOID), ("inherit", w.BOOL)]

        self.Info = Info
        self.overlap = Overlap()
        k = self.api
        k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
        k.CreateFileW.restype = w.HANDLE
        k.LockFileEx.argtypes = [
            w.HANDLE,
            w.DWORD,
            w.DWORD,
            w.DWORD,
            w.DWORD,
            ctypes.POINTER(Overlap),
        ]
        k.CloseHandle.argtypes = [w.HANDLE]
        k.GetFileInformationByHandle.argtypes = [w.HANDLE, ctypes.POINTER(Info)]
        k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        k.OpenProcess.restype = w.HANDLE
        k.GetProcessId.argtypes = [w.HANDLE]
        k.GetProcessId.restype = w.DWORD
        k.GetProcessTimes.argtypes = [
            w.HANDLE,
            ctypes.POINTER(w.FILETIME),
            ctypes.POINTER(w.FILETIME),
            ctypes.POINTER(w.FILETIME),
            ctypes.POINTER(w.FILETIME),
        ]
        k.SetHandleInformation.argtypes = [w.HANDLE, w.DWORD, w.DWORD]
        k.LocalFree.argtypes = [w.LPVOID]
        a = ctypes.WinDLL("advapi32", use_last_error=True)
        a.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            w.LPCWSTR,
            w.DWORD,
            ctypes.POINTER(w.LPVOID),
            ctypes.POINTER(w.DWORD),
        ]
        a.GetSecurityDescriptorDacl.argtypes = [
            w.LPVOID,
            ctypes.POINTER(w.BOOL),
            ctypes.POINTER(w.LPVOID),
            ctypes.POINTER(w.BOOL),
        ]
        a.SetSecurityInfo.argtypes = [
            w.HANDLE,
            ctypes.c_int,
            w.DWORD,
            w.LPVOID,
            w.LPVOID,
            w.LPVOID,
            w.LPVOID,
        ]
        descriptor = w.LPVOID()
        if not a.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            "D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;OW)", 1, ctypes.byref(descriptor), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        security = Security(ctypes.sizeof(Security), descriptor, False)
        path = Path(path)
        try:
            if existing_only:
                access = 0x80000000 if read_only else 0xC0000000
                h = k.CreateFileW(str(path), access, 3, None, 3, 0x00200080, None)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                h = k.CreateFileW(
                    str(path), 0xC0060000, 3, ctypes.byref(security), 4, 0x00200080, None
                )
            if not existing_only and h != w.HANDLE(-1).value:
                present = w.BOOL()
                defaulted = w.BOOL()
                dacl = w.LPVOID()
                if not a.GetSecurityDescriptorDacl(
                    descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
                ):
                    k.CloseHandle(h)
                    raise ctypes.WinError(ctypes.get_last_error())
                error = a.SetSecurityInfo(h, 1, 0x80000004, None, None, dacl, None)
                if error:
                    k.CloseHandle(h)
                    raise ctypes.WinError(error)
        finally:
            k.LocalFree(descriptor)
        if h == w.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        self.handle = h
        try:
            info = Info()
            if not k.GetFileInformationByHandle(h, ctypes.byref(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            if info.attributes & 0x400:
                raise OSError("reparse lock identity forbidden")
            if not k.LockFileEx(
                h, 1 | (2 if exclusive else 0), 0, 1, 0, ctypes.byref(self.overlap)
            ):
                raise BlockingIOError("OS lifetime participant still owns mode")
            self.file_identity = self.file_id()
            self.process = k.OpenProcess(0x1000, False, os.getpid())
            if not self.process:
                raise ctypes.WinError(ctypes.get_last_error())
            self.creation_identity = self.process_id()
        except BaseException:
            self.close()
            raise

    def file_id(self):
        info = self.Info()
        if not self.handle or not self.api.GetFileInformationByHandle(
            self.handle, ctypes.byref(info)
        ):
            raise OSError("invalid lifetime handle")
        return info.volume, info.index_high, info.index_low

    def process_id(self):
        times = [w.FILETIME() for _ in range(4)]
        if not self.process or not self.api.GetProcessTimes(
            self.process, *(ctypes.byref(t) for t in times)
        ):
            raise OSError("invalid process identity")
        return self.api.GetProcessId(self.process), times[0].dwHighDateTime, times[0].dwLowDateTime

    def verify(self):
        if self.file_id() != self.file_identity or self.process_id() != self.creation_identity:
            raise OSError("lifetime identity mismatch")

    def close(self):
        for name in ("handle", "process"):
            handle = getattr(self, name, None)
            if handle:
                self.api.CloseHandle(handle)
                setattr(self, name, None)
