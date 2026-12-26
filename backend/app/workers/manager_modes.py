"""Registered GPU modes with process-lifetime participation and recovery authority."""

import json
import os
from pathlib import Path
from uuid import uuid4

from app.workers.gpu_admission import DeviceHandle
from app.workers.mode_authority import locked, retirement_fenced
from app.workers.mode_lifetime import NativeLifetime

MODE_KEY = (1279476551, 1)
GPU_KEY = (1279476551, 0)


class ModeRejected(RuntimeError):
    pass


class Participation:
    def __init__(self, registry, mode, db, lifetime, generation):
        self.registry, self.mode, self.db, self.lifetime = registry, mode, db, lifetime
        self.generation = generation
        self.stopping = False

    def checkpoint(self):
        if self.stopping:
            raise ModeRejected("participant stopping; task permission revoked")
        try:
            self.lifetime.verify()
            self.registry._recovery_fence()
            value = self.registry.read()
            if (
                value["mode"] != self.mode
                or value["generation"] != self.generation
                or value["state"] == "QUARANTINED"
            ):
                raise OSError("generation mismatch")
            self.db.execute("SELECT 1")
        except Exception as exc:
            self.stopping = True
            self.registry.quarantine(self.mode)
            raise ModeRejected(
                "participation lost; stop taking tasks and drain before close"
            ) from exc

    def execute(self, *args, **kwargs):
        self.checkpoint()
        return self.db.execute(*args, **kwargs)

    def close(self):
        # Call after cleanup. D1 inherited physical GPU handles independently fence orphans.
        try:
            self.db.close()
        finally:
            self.lifetime.close()
            self.stopping = True


class ModeRegistry:
    def __init__(self, connect, path, gpu_path, *, _laboratory=False):
        self.connect = connect
        self.path = Path(path).resolve()
        self.gpu_path = Path(gpu_path).resolve()
        self.lock_path = self.gpu_path.with_name(self.gpu_path.name + ".mode-lifetime")
        self.laboratory_only = _laboratory
        self.anchor_path = (
            self.path.parent / "lab-installation-admin/registration.json"
            if _laboratory
            else self.gpu_path.with_name(self.gpu_path.name + ".installation-admin")
            / "registration.json"
        )
        self.authority_path = self.anchor_path.parent / "authority.json"

    @classmethod
    def laboratory(cls, connect, path, gpu_path, *, installation_id=None):
        from .mode_authority import register_new_installation

        r = cls(connect, path, gpu_path, _laboratory=True)
        if not r.path.exists() and not r.anchor_path.exists():
            return register_new_installation(
                connect,
                path,
                gpu_path,
                administrator_ack="REGISTER_NEW_INSTALLATION_ONLY",
                laboratory=True,
                installation_id=installation_id,
            )
        return r

    def installation(self):
        from .mode_authority import check_paths, protected_read

        try:
            value = protected_read(self.anchor_path)
            check_paths(self, value)
            return value
        except (OSError, ValueError, RuntimeError) as error:
            raise ModeRejected("trusted installation configuration required") from error

    @locked
    def read(self):
        from .mode_authority import digest, file_identity, protected_read

        anchor = self.installation()
        value = self.inspect_mode()
        try:
            ledger = protected_read(self.authority_path)
            if (
                ledger["installation_id"] != anchor["installation_id"]
                or ledger["mode_sha256"] != digest(self.path)
                or ledger["mode_file_identity"] != file_identity(self.path)
                or ledger["anchor_file_identity"] != file_identity(self.anchor_path)
            ):
                raise ValueError("mode authority mismatch")
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            raise ModeRejected("mode authority mismatch") from error
        return value

    @locked
    def note_journal(self):
        from .mode_authority import digest, protected_read
        from .mode_authority import protected_atomic as atomic

        ledger = protected_read(self.authority_path)
        if retirement_fenced(self.gpu_path):
            raise ModeRejected("retirement fence")
        ledger["journal_sha256"] = digest(self.path.parent / "state.journal")
        if json.loads((self.path.parent / "state.journal").read_text()).get("to") == "QUARANTINED":
            ledger["recovery_required"] = True
        from app.manager_ipc.winpipe import Peer

        peer = Peer(os.getpid())
        try:
            ledger["journal_owner"] = peer.record()
            self._journal_writer = peer.record()
        finally:
            peer.close()
        atomic(self.authority_path, ledger)

    def inspect_mode(self):
        if not self.path.exists():
            raise ModeRejected("mode configuration missing")
        value = json.loads(self.path.read_text(encoding="utf-8"))
        if (
            set(value) != {"mode", "state", "generation"}
            or value["mode"] not in {"legacy", "manager"}
            or value["state"] not in {"STOPPED", "QUARANTINED"}
        ):
            raise ModeRejected("invalid mode configuration")
        return value

    @locked
    def write(self, value, *, _transition_from=None):
        self.installation()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + "." + uuid4().hex)
        from .mode_authority import digest, protected_read
        from .mode_authority import protected_atomic as atomic

        ledger = protected_read(self.authority_path)
        if retirement_fenced(self.gpu_path):
            raise ModeRejected("retirement fence")
        transitions = []
        if _transition_from is not None and ledger["recovery_required"]:
            if _transition_from != self.inspect_mode():
                raise ModeRejected("switch generation changed")
            self._recovery_fence()
            transitions = list(ledger.get("authorized_transitions", []))
            if len(transitions) >= 8:
                raise ModeRejected("mode authorization capacity exhausted")
            receipt = protected_read(self.path.parent / "recovery-admin/recovery.committed.json")
            transitions.append(
                {
                    "from": _transition_from,
                    "to": value,
                    "recovery_generation": receipt["recovery_generation"],
                }
            )
        try:
            with temp.open("x", encoding="utf-8") as file:
                json.dump(value, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, self.path)
            ledger["authorized_transitions"] = transitions
            from .mode_authority import file_identity

            ledger["mode_file_identity"] = file_identity(self.path)
            ledger["mode_sha256"] = digest(self.path)
            ledger["recovery_required"] |= value["state"] == "QUARANTINED"
            atomic(self.authority_path, ledger)
        finally:
            temp.unlink(missing_ok=True)

    def quarantine(self, mode):
        # Atomic replacement is fail-closed: any replacement invalidates generations.
        if self.inspect_mode()["state"] != "QUARANTINED":
            self.write({"mode": mode, "state": "QUARANTINED", "generation": str(uuid4())})

    def _recovery_fence(self):
        from .mode_authority import verify_recovery

        if not verify_recovery(self):
            raise ModeRejected("recovery authority incomplete or tampered")

    def switch(self, mode):
        if self.read()["state"] == "QUARANTINED":
            raise ModeRejected("quarantine requires offline administrator recovery")
        self._recovery_fence()
        if mode not in {"legacy", "manager"}:
            raise ValueError("unsupported mode")
        lifetime = db = None
        device = DeviceHandle(self.gpu_path)
        try:
            try:
                lifetime = NativeLifetime(self.lock_path, exclusive=True)
            except OSError as exc:
                raise ModeRejected("OS lifetime participants must exit") from exc
            db = self.connect()
            db.autocommit = True
            if not db.execute("SELECT pg_try_advisory_lock(%s,%s)", MODE_KEY).fetchone()[0]:
                raise ModeRejected("database mode participants must exit")
            if (
                not db.execute("SELECT pg_try_advisory_lock(%s,%s)", GPU_KEY).fetchone()[0]
                or not device.acquire()
            ):
                self.quarantine(mode)
                raise ModeRejected("GPU cleanup unconfirmed; quarantined")
            self._recovery_fence()
            value = {"mode": mode, "state": "STOPPED", "generation": str(uuid4())}
            self.write(value, _transition_from=self.inspect_mode())
            return value
        finally:
            device.close()
            if db:
                db.close()
            if lifetime:
                lifetime.close()

    def participate(self, mode):
        self._recovery_fence()
        if mode not in {"legacy", "manager"}:
            raise ValueError("unsupported mode")
        lifetime = db = None
        value = self.read()
        if value["mode"] != mode or value["state"] == "QUARANTINED":
            raise ModeRejected("mode mismatch or quarantined")
        try:
            try:
                lifetime = NativeLifetime(self.lock_path, exclusive=mode == "manager")
            except OSError as exc:
                raise ModeRejected("OS lifetime ownership unavailable") from exc
            db = self.connect()
            db.autocommit = True
            if not db.execute("SELECT pg_try_advisory_lock_shared(%s,%s)", MODE_KEY).fetchone()[0]:
                raise ModeRejected("mode switch in progress")
            self._recovery_fence()
            value = self.read()
            if value["mode"] != mode or value["state"] == "QUARANTINED":
                raise ModeRejected("mode mismatch or quarantined")
            return Participation(self, mode, db, lifetime, value["generation"])
        except BaseException:
            if db:
                db.close()
            if lifetime:
                lifetime.close()
            raise
