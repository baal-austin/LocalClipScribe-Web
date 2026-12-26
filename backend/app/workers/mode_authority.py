"""Protected installation registration and one fail-closed recovery predicate."""

import hashlib
import json
import os
import threading
import time
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from uuid import UUID, uuid4

_CONTROL_LOCK = threading.RLock()
_LOCAL = threading.local()


@contextmanager
def authority_transaction(registry):
    import msvcrt

    with _CONTROL_LOCK:
        path = registry.authority_path.parent / "authority.lock"
        if getattr(_LOCAL, "path", None) == path:
            yield
            return
        # Installation validation precedes creating or locking this control file.
        registry.installation()
        with path.open("a+b") as stream:
            stream.seek(0)
            end = time.monotonic() + 2
            while True:
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= end:
                        raise
                    time.sleep(0.01)
            _LOCAL.path = path
            try:
                yield
            finally:
                _LOCAL.path = None
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def locked(method):
    @wraps(method)
    def run(registry, *args, **kwargs):
        with authority_transaction(registry):
            return method(registry, *args, **kwargs)

    return run


def file_identity(path):
    info = Path(path).stat(follow_symlinks=False)
    if info.st_file_attributes & 0x400:
        raise ValueError("reparse object")
    return [info.st_dev, info.st_ino, info.st_ctime_ns]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + "." + uuid4().hex)
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def protected_read(path):
    from app.manager_ipc.winpipe import current_sid, read_key_file

    sid = current_sid()
    return json.loads(read_key_file(Path(path), [sid], [sid]))


def protected_create(path, value):
    from app.manager_ipc.winpipe import create_key_file, current_sid

    sid = current_sid()
    create_key_file(Path(path), json.dumps(value).encode(), sid, [sid])


def protected_atomic(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + "." + uuid4().hex)
    protected_create(temporary, value)
    os.replace(temporary, path)


def check_paths(registry, anchor):
    expected = {
        "mode_path": str(registry.path),
        "gpu_path": str(registry.gpu_path),
        "root": str(registry.path.parent),
        "purpose": "laboratory" if registry.laboratory_only else "gpu-runtime",
    }
    if any(anchor.get(k) != v for k, v in expected.items()):
        raise ValueError("installation binding")
    if UUID(anchor["installation_id"]).int == 0:
        raise ValueError("installation identity")
    for path in [registry.path, registry.gpu_path, registry.anchor_path, registry.authority_path]:
        for parent in [path, *path.parents]:
            if parent.exists() and parent.lstat().st_file_attributes & 0x400:
                raise ValueError("reparse installation")


def current_journal_owner(registry, ledger):
    event = json.loads((registry.path.parent / "state.journal").read_text())
    if event.get("to") not in {"ATTESTING", "LOADING", "READY", "RUNNING", "DRAINING"}:
        return False
    from app.manager_ipc.winpipe import Peer

    owner = ledger.get("journal_owner")
    if (
        not owner
        or owner["pid"] != os.getpid()
        or getattr(registry, "_journal_writer", None) != owner
    ):
        return False
    peer = Peer(owner["pid"])
    try:
        return peer.record() == owner
    finally:
        peer.close()


def retirement_dir(path):
    path = Path(path)
    return path.with_name(path.name + ".retirement-admin")


def retirement_veto(path):
    path = Path(path)
    return path.with_name(path.name + ".retirement-veto")


def retirement_fenced(path):
    """Either marker, even partial, dangling or unreadable, bars the old entry."""
    for marker in (retirement_dir(path), retirement_veto(path)):
        try:
            marker.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        return True
    return False


def offline_fence(registry, ledger):
    """D1 cannot authorize a cold receipt or complete an interrupted handoff."""
    if retirement_fenced(registry.gpu_path):
        return True
    if any(key in ledger for key in ("start_pending", "cold_transaction", "evidence_kind")):
        return True
    for marker in (
        registry.authority_path.parent / "start.pending.json",
        registry.path.parent / "cold-recovery-admin",
    ):
        try:
            marker.lstat()  # includes dangling links; access denied is not absence
        except FileNotFoundError:
            continue
        return True
    return False


def _verify_recovery(registry, *, require_recovery=False):
    """Used by participation, ordinary switch, and recovered Runtime startup."""
    try:
        anchor = registry.installation()
        registry.read()
        ledger = protected_read(registry.authority_path)
        if offline_fence(registry, ledger):
            return False
        if ledger["installation_id"] != anchor["installation_id"] or ledger[
            "mode_sha256"
        ] != digest(registry.path):
            return False
        journal = registry.path.parent / "state.journal"
        if ledger["journal_sha256"] != digest(journal):
            return False
        folder = registry.path.parent / "recovery-admin"
        artifacts = [
            folder / n for n in ["profile.json", "recovery.pending.json", "recovery.committed.json"]
        ]
        if not ledger["recovery_required"]:
            if require_recovery or any(p.exists() for p in artifacts):
                return False
            event = json.loads(journal.read_text())
            if event["to"] == "STOPPED":
                return True
            return current_journal_owner(registry, ledger)
        profile, pending, receipt = (protected_read(p) for p in artifacts)
        mode = registry.inspect_mode()
        fields = {
            "verified",
            "binding_sha256",
            "confirmation_sha256",
            "operator_sid",
            "old_mode_generation",
            "manager_generation",
            "reason",
            "recovery_generation",
            "timestamp",
            "transaction",
            "original_mode",
            "journal_sha256",
            "mode",
        }
        if set(receipt) != fields or receipt["verified"] is not True:
            return False
        expected = dict(receipt)
        expected.pop("mode", None)
        if pending != expected or receipt["transaction"] != "COMMITTED":
            return False
        effective = receipt["mode"]
        if receipt["recovery_generation"] != effective["generation"]:
            return False
        transitions = ledger.get("authorized_transitions", [])
        if len(transitions) > 8:
            return False
        for transition in transitions:
            if (
                transition["from"] != effective
                or transition["recovery_generation"] != receipt["recovery_generation"]
            ):
                return False
            effective = transition["to"]
            if effective["state"] != "STOPPED" or effective["mode"] not in {"manager", "legacy"}:
                return False
            if UUID(effective["generation"]).int == 0:
                return False
        if effective != mode:
            return False
        if receipt["binding_sha256"] != digest(artifacts[0]):
            return False
        if profile["installation"] != anchor["installation_id"]:
            return False
        if (
            profile["mode"] != receipt["original_mode"]
            or profile["mode"]["generation"] != receipt["old_mode_generation"]
        ):
            return False
        if (
            profile["manager_generation"] != receipt["manager_generation"]
            or profile["reason"] != receipt["reason"]
        ):
            return False
        if (
            profile["root"] != str(registry.path.parent)
            or profile["mode_path"] != str(registry.path)
            or profile["gpu_path"] != str(registry.gpu_path)
            or profile["journal_path"] != str(journal)
        ):
            return False
        if profile["journal_sha256"] != receipt["journal_sha256"]:
            return False
        archive = folder / ("quarantine-" + UUID(receipt["manager_generation"]).hex + ".json")
        if digest(archive) != receipt["journal_sha256"]:
            return False
        if (
            digest(journal) != receipt["journal_sha256"]
            and json.loads(journal.read_text())["to"] != "STOPPED"
        ):
            return current_journal_owner(registry, ledger)
        return True
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return False


def verify_recovery(registry, *, require_recovery=False):
    try:
        with authority_transaction(registry):
            return _verify_recovery(registry, require_recovery=require_recovery)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return False


def register_new_installation(
    connect, path, gpu_path, *, administrator_ack, installation_id=None, laboratory=False
):
    """Trusted NEW-installation provisioning only; never repairs missing config.

    Existing mode/authority is never overwritten, particularly no quarantine.
    Ordinary GPU entry points do not call this function.
    """
    if administrator_ack != "REGISTER_NEW_INSTALLATION_ONLY":
        raise ValueError("installer confirmation")
    from app.workers.manager_modes import ModeRegistry

    r = ModeRegistry(connect, path, gpu_path, _laboratory=laboratory)
    if any(
        p.exists()
        for p in [r.path, r.anchor_path, r.authority_path, r.path.parent / "state.journal"]
    ):
        raise ValueError("existing installation cannot be reprovisioned")
    if retirement_fenced(r.gpu_path):
        raise ValueError("retired resource cannot be reprovisioned")
    if not laboratory and r.gpu_path.exists():
        raise ValueError("existing GPU resource cannot be reenrolled as a new installation")
    r.path.parent.mkdir(parents=True, exist_ok=True)
    value = {
        "schema": 1,
        "installation_id": str(installation_id or uuid4()),
        "purpose": "laboratory" if laboratory else "gpu-runtime",
        "root": str(r.path.parent),
        "mode_path": str(r.path),
        "gpu_path": str(r.gpu_path),
    }
    protected_create(r.anchor_path, value)
    atomic(r.path, {"mode": "legacy", "state": "STOPPED", "generation": str(uuid4())})
    journal = r.path.parent / "state.journal"
    atomic(journal, {"to": "STOPPED", "generation": str(uuid4()), "reason": "NEW_INSTALLATION"})
    protected_create(
        r.authority_path,
        {
            "installation_id": value["installation_id"],
            "mode_sha256": digest(r.path),
            "journal_sha256": digest(journal),
            "recovery_required": False,
            "mode_file_identity": file_identity(r.path),
            "anchor_file_identity": file_identity(r.anchor_path),
        },
    )
    return r
