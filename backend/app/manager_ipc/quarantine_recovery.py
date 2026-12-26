"""Offline administrator recovery. Never called by IPC, API, or normal Workers.

An installation must have been supervised by a named, non-breakaway Job before
launch. Legacy incidents without that evidence are inspect-only, not guessed safe.
"""

import argparse
import ctypes
import hashlib
import json
import os
import socket
from contextlib import ExitStack
from ctypes import wintypes as w
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from app.workers.gpu_admission import DeviceHandle
from app.workers.manager_modes import GPU_KEY, MODE_KEY, ModeRegistry
from app.workers.mode_lifetime import NativeLifetime

from .winpipe import K, address, current_sid, read_key_file


class RecoveryDenied(RuntimeError):
    pass


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic(path, value):
    path = Path(path)
    if path.parent.name=='recovery-admin':
        from app.workers.mode_authority import protected_atomic
        protected_atomic(path,value)
        return
    temporary = path.with_name(path.name + "." + uuid4().hex)
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def job_empty(name):
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenJobObjectW.argtypes = [w.DWORD, w.BOOL, w.LPCWSTR]
    api.OpenJobObjectW.restype = w.HANDLE
    handle = api.OpenJobObjectW(4, False, name)
    if not handle:
        if ctypes.get_last_error() == 2:
            # A non-breakaway named job is destroyed only after all members exit
            # and all handles close. This is not a PID-existence inference.
            return
        raise RecoveryDenied("JOB_QUERY_UNCONFIRMED")
    try:

        class Accounting(ctypes.Structure):
            _fields_ = [(n, ctypes.c_longlong) for n in ("a", "b", "c", "d")] + [
                (n, w.DWORD) for n in ("faults", "total", "active", "terminated")
            ]

        info = Accounting()
        api.QueryInformationJobObject.argtypes = [
            w.HANDLE,
            ctypes.c_int,
            w.LPVOID,
            w.DWORD,
            w.LPVOID,
        ]
        if not api.QueryInformationJobObject(
            handle, 1, ctypes.byref(info), ctypes.sizeof(info), None
        ):
            raise RecoveryDenied("JOB_QUERY_UNCONFIRMED")
        if info.active:
            raise RecoveryDenied("PROCESS_TREE_ACTIVE")
    finally:
        K.CloseHandle(handle)


def process_exited(record):
    # A live reused PID is explicitly rejected even though the old object exited.
    ctypes.set_last_error(0)
    handle = K.OpenProcess(0x101000, False, record["pid"])
    if not handle:
        if ctypes.get_last_error() == 87:
            return  # meaningful ONLY together with named Job destruction proof
        raise RecoveryDenied("PROCESS_QUERY_UNCONFIRMED")
    try:
        times = [w.FILETIME() for _ in range(4)]
        if not K.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            raise RecoveryDenied("PROCESS_IDENTITY_UNCONFIRMED")
        creation = times[0].dwHighDateTime << 32 | times[0].dwLowDateTime
        if creation != record["creation"]:
            raise RecoveryDenied("PROCESS_IDENTITY_MISMATCH")
        if K.WaitForSingleObject(handle, 0) != 0:
            raise RecoveryDenied("PROCESS_ACTIVE")
    finally:
        K.CloseHandle(handle)


def physical_identity(lifetime, device):
    info = lifetime.Info()
    if not lifetime.api.GetFileInformationByHandle(device.handle, ctypes.byref(info)):
        raise RecoveryDenied("PHYSICAL_IDENTITY_UNCONFIRMED")
    if info.attributes & 0x400:
        raise RecoveryDenied("PHYSICAL_REPARSE_FORBIDDEN")
    return [info.volume, info.index_high, info.index_low]


def database_identity(db):
    row = db.execute(
        "SELECT current_database(),oid,inet_server_addr()::text,inet_server_port() FROM pg_database WHERE datname=current_database()"
    ).fetchone()
    system = db.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
    return {"database": row[0], "oid": row[1], "server": row[2], "port": row[3], "cluster": system}


class Recovery:
    def __init__(self, registry, journal, profile):
        self.registry, self.journal, self.profile = registry, Path(journal), Path(profile)

    def inspect(self):
        # No lock acquisition, file creation, permission changes, or DB writes.
        mode = self.registry.inspect_mode()
        event = json.loads(self.journal.read_text(encoding="utf-8"))
        return {
            "mode": mode,
            "journal": event,
            "journal_sha256": digest(self.journal),
            "supervised_evidence_available": self.profile.is_file(),
            "read_only": True,
        }

    def binding(self):
        from app.workers.mode_authority import offline_fence, protected_read

        if offline_fence(self.registry, protected_read(self.registry.authority_path)):
            raise RecoveryDenied("INCOMPATIBLE_RECOVERY_FENCE")
        sid = current_sid()
        value = json.loads(read_key_file(self.profile, [sid], [sid]))
        r = self.registry
        event = json.loads(self.journal.read_text(encoding="utf-8"))
        expected = {
            "root": str(r.path.parent),
            "mode_path": str(r.path),
            "gpu_path": str(r.gpu_path),
            "journal_path": str(self.journal.resolve()),
        }
        if any(value.get(k) != v for k, v in expected.items()):
            raise RecoveryDenied("ORIGINAL_PATH_BINDING")
        UUID(value["installation"])
        if value["installation"] != r.installation()["installation_id"]:
            raise RecoveryDenied("INSTALLATION_IDENTITY")
        UUID(value["manager_generation"])
        if (
            len(value.get("processes", [])) < 2
            or len(value["processes"]) > 64
            or {x.get("role") for x in value["processes"]} != {"manager", "supervisor"}
        ):
            raise RecoveryDenied("PROCESS_EVIDENCE_REQUIRED")
        for path in [r.gpu_path, self.profile, self.journal, r.path]:
            for ancestor in [path, *path.parents]:
                if ancestor.exists() and ancestor.lstat().st_file_attributes & 0x400:
                    raise RecoveryDenied("REPARSE_IDENTITY_FORBIDDEN")
        if value.get("fence") != "named-nonbreakaway-before-execution-v1":
            raise RecoveryDenied("UNSUPERVISED_INCIDENT")
        if (
            value["job_name"]
            != "Local\\lcs-recovery-" + value["installation"] + "-" + value["manager_generation"]
        ):
            raise RecoveryDenied("JOB_IDENTITY")
        if (
            event.get("to") != "QUARANTINED"
            or event.get("generation") != value["manager_generation"]
            or event.get("reason") != value["reason"]
            or digest(self.journal) != value["journal_sha256"]
        ):
            raise RecoveryDenied("QUARANTINE_GENERATION")
        current = r.read()
        pending = self.profile.parent / "recovery.pending.json"
        interrupted = json.loads(pending.read_text()) if pending.exists() else None
        intermediate = (
            interrupted is not None
            and interrupted.get("transaction") == "PREPARED"
            and interrupted.get("original_mode") == value["mode"]
            and interrupted.get("manager_generation") == value["manager_generation"]
            and interrupted.get("journal_sha256") == value["journal_sha256"]
            and current
            == {
                "mode": "manager",
                "state": "STOPPED",
                "generation": interrupted.get("recovery_generation"),
            }
        )
        if (current != value["mode"] and not intermediate) or value["mode"][
            "state"
        ] != "QUARANTINED":
            raise RecoveryDenied("MODE_GENERATION")
        return value

    def confirmation_digest(self):
        pending = self.profile.parent / "recovery.pending.json"
        value = {
            "profile": digest(self.profile),
            "mode": self.registry.read(),
            "pending": digest(pending) if pending.exists() else None,
        }
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def run(self, *, recover=False, confirmation=None, fault=None):
        """Verify and commit under continuous OS+DB+GPU exclusion. Never steal."""
        from app.workers.mode_authority import retirement_fenced

        r = self.registry
        if retirement_fenced(r.gpu_path):
            raise RecoveryDenied("RETIRED_DEVICE")
        with ExitStack() as stack:
            lifetime = NativeLifetime(r.lock_path, exclusive=True)
            stack.callback(lifetime.close)
            db = r.connect()
            stack.callback(db.close)
            db.autocommit = True
            db.execute("SET statement_timeout=2000")
            db.execute("SET lock_timeout=1000")
            for key in (MODE_KEY, GPU_KEY):
                if not db.execute("SELECT pg_try_advisory_lock(%s,%s)", key).fetchone()[0]:
                    raise RecoveryDenied("DATABASE_OWNER_ACTIVE")
            if retirement_fenced(r.gpu_path):
                raise RecoveryDenied("RETIRED_DEVICE")
            value = self.binding()
            if database_identity(db) != value["database_identity"]:
                raise RecoveryDenied("DATABASE_INSTALLATION_IDENTITY")
            device = DeviceHandle(r.gpu_path)
            stack.callback(device.close)
            if not device.acquire():
                raise RecoveryDenied("PHYSICAL_OWNER_ACTIVE")
            if physical_identity(lifetime, device) != value["physical_file_identity"]:
                raise RecoveryDenied("PHYSICAL_FILE_IDENTITY")
            if list(lifetime.file_id()) != value["lifetime_file_identity"]:
                raise RecoveryDenied("LOCK_OBJECT_IDENTITY")
            for record in value["processes"]:
                process_exited(record)
            job_empty(value["job_name"])
            api = ctypes.WinDLL("kernel32", use_last_error=True)
            api.WaitNamedPipeW.argtypes = [w.LPCWSTR, w.DWORD]
            ctypes.set_last_error(0)
            if api.WaitNamedPipeW(
                address(value["installation"]), 1
            ) or ctypes.get_last_error() not in (2, 3):
                raise RecoveryDenied("IPC_ENDPOINT_NOT_GONE")
            registered = db.execute(
                "SELECT lock_path,host FROM gpu_admission WHERE resource='gpu0'"
            ).fetchone()
            if registered != (str(r.gpu_path), socket.gethostname()):
                raise RecoveryDenied("GPU_REGISTRATION_MISMATCH")
            fingerprint = digest(self.profile)
            result = {
                "verified": True,
                "binding_sha256": fingerprint,
                "confirmation_sha256": self.confirmation_digest(),
                "operator_sid": current_sid(),
                "old_mode_generation": value["mode"]["generation"],
                "manager_generation": value["manager_generation"],
                "reason": value["reason"],
            }
            if not recover:
                return result
            if confirmation != "RECOVER:" + result["confirmation_sha256"]:
                raise RecoveryDenied("EXPLICIT_BOUND_ADMIN_CONFIRMATION_REQUIRED")
            folder = self.profile.parent
            pending = folder / "recovery.pending.json"
            if pending.exists():
                previous = json.loads(pending.read_text())
                if (
                    previous.get("transaction") != "PREPARED"
                    or previous.get("original_mode") != value["mode"]
                ):
                    raise RecoveryDenied("RECOVERY_INTERRUPTED_REVERIFY_REQUIRED")
                atomic(
                    folder / ("recovery-" + previous["recovery_generation"] + "-interrupted.json"),
                    previous,
                )
            # Keep the basename short on installations without long-path opt-in.
            # Full generation and SHA remain bound in the receipt and profile.
            archive = folder / ("quarantine-" + UUID(value["manager_generation"]).hex + ".json")
            if archive.exists():
                if digest(archive) != value["journal_sha256"]:
                    raise RecoveryDenied("QUARANTINE_ARCHIVE_MISMATCH")
            else:
                temporary = archive.with_name(archive.name + "." + uuid4().hex)
                with temporary.open("xb") as stream:
                    stream.write(self.journal.read_bytes())
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, archive)
            generation = str(uuid4())
            event = dict(
                result,
                recovery_generation=generation,
                timestamp=datetime.now(UTC).isoformat(),
                transaction="PREPARED",
                original_mode=value["mode"],
                journal_sha256=value["journal_sha256"],
            )
            atomic(pending, event)  # startup rejects from here until the durable commit
            if fault:
                fault("prepared")
            # DB loss before the file commit cannot authorize startup.
            db.execute("SELECT 1")
            mode = {"mode": "manager", "state": "STOPPED", "generation": generation}
            r.write(mode)
            if fault:
                fault("mode_written")
            db.execute("SELECT 1")
            receipt = dict(event, transaction="COMMITTED", mode=mode)
            atomic(folder / ("recovery-" + generation + ".json"), receipt)
            atomic(folder / "recovery.committed.json", receipt)
            # Preserve PREPARED history, do not remove the interruption fence.
            atomic(pending, dict(event, transaction="COMMITTED"))
            return dict(result, recovered=True, recovery_generation=generation)


def recovered_start_allowed(registry, journal):
    """Called only while the Manager owns OS and DB mode protection."""
    from app.workers.mode_authority import verify_recovery
    return Path(journal).resolve()==registry.path.parent/"state.journal" and verify_recovery(registry, require_recovery=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=["inspect", "verify", "recover"], nargs="?", default="inspect"
    )
    parser.add_argument("--root", required=True)
    parser.add_argument("--gpu-lock", required=True)
    parser.add_argument("--confirm")
    args = parser.parse_args()
    import psycopg

    root = Path(args.root).resolve()
    registry = ModeRegistry(
        lambda: psycopg.connect(os.environ["LCS_RECOVERY_ADMIN_DSN"], connect_timeout=3),
        root / "mode.json",
        args.gpu_lock,
    )
    tool = Recovery(registry, root / "state.journal", root / "recovery-admin/profile.json")
    try:
        result = (
            tool.inspect()
            if args.action == "inspect"
            else tool.run(recover=args.action == "recover", confirmation=args.confirm)
        )
        print(json.dumps(result))
    except Exception as error:  # noqa: BLE001 -- public exception type only
        print(
            json.dumps(
                {
                    "verified": False,
                    "error_type": type(error).__name__,
                    "code": str(error)
                    if isinstance(error, RecoveryDenied)
                    else "RECOVERY_CHECK_FAILED",
                }
            )
        )
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
