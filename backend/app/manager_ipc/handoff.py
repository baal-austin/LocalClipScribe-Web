"""R3-D2. Single-use supervised bootstrap. Only new CPU laboratories are admitted.

There is no model, READY grant, restart, recovery command or release of the
persistent fence in this module. A successful rehearsal also ends stopped.
"""

import ctypes as c
import json
import os
import re
import socket
import sys
import time
from contextlib import ExitStack, closing, contextmanager
from ctypes import wintypes as w
from pathlib import Path
from uuid import UUID, uuid4

from app.workers.gpu_admission import DeviceHandle
from app.workers.manager_modes import GPU_KEY, MODE_KEY
from app.workers.mode_authority import (
    authority_transaction,
    digest,
    protected_atomic,
    protected_create,
    protected_read,
)
from app.workers.mode_lifetime import NativeLifetime

from .quarantine_recovery import RecoveryDenied, database_identity, physical_identity
from .suspended_job import SuspendedJob
from .winpipe import Descriptor, Peer, Pipe, current_sid, declare, image_digest


class BootstrapPipe(Pipe):
    @staticmethod
    def endpoint(channel):
        return r"\\.\pipe\lcs-supervisor-once-" + str(UUID(str(channel)))


def require(condition, reason):
    if not condition:
        raise RecoveryDenied(reason)


def remaining(end):
    seconds = end - time.monotonic()
    require(seconds > 0, "BOOTSTRAP_TIMEOUT")
    return seconds


def send(pipe, value, end):
    packet = json.dumps(value, sort_keys=True, allow_nan=False).encode("ascii")
    require(len(packet) <= 4096, "HANDOFF_FRAME")
    pipe.write(len(packet).to_bytes(2, "big") + packet, remaining(end))


def receive(pipe, end):
    remaining(end)
    size = int.from_bytes(pipe.read_exact(2, end), "big")
    require(0 < size <= 4096, "HANDOFF_FRAME")
    packet = pipe.read_exact(size, end)
    result = json.loads(packet)
    require(
        type(result) is dict
        and packet == json.dumps(result, sort_keys=True, allow_nan=False).encode("ascii"),
        "HANDOFF_RECORD",
    )
    return result


def lab_anchor(r):
    require(r.laboratory_only, "LAB_ONLY")
    anchor = r.installation()
    require(
        anchor["purpose"] == "laboratory"
        and r.path.name == "mode.json"
        and r.gpu_path == r.path.parent / "fixture.lock",
        "LAB_PATH",
    )
    try:
        (r.path.parent / "cold-recovery-admin").lstat()
    except FileNotFoundError:
        pass
    else:
        raise RecoveryDenied("COLD_FENCE")
    return anchor


def lab_identity(r):
    anchor = lab_anchor(r)
    mode = r.read()
    require(mode["mode"] == "manager" and mode["state"] == "STOPPED", "STOPPED_REQUIRED")
    return {
        "installation": anchor["installation_id"],
        "mode_generation": mode["generation"],
        "registration": digest(r.anchor_path),
        "mode_sha": digest(r.path),
        "journal": digest(r.path.parent / "state.journal"),
    }


def registration(db):
    return db.execute("SELECT lock_path,host FROM gpu_admission WHERE resource='gpu0'").fetchone()


def session(r):
    db = r.connect()
    try:
        db.autocommit = True
        db.execute("SET statement_timeout=1500")
        db.execute("SET lock_timeout=500")
        require(
            re.fullmatch("lcs_d2_[a-f0-9]{32}", db.info.dbname) and db.info.host == "127.0.0.1",
            "ISOLATED_DATABASE_REQUIRED",
        )
        require(
            registration(db) == (str(r.gpu_path), socket.gethostname()),
            "RESOURCE_REGISTRATION",
        )
        return db
    except BaseException:
        db.close()
        raise


@contextmanager
def exclusive(r, tag):
    lab_identity(r)
    with lab_locks(r, tag) as (binding, proof, _, _):
        yield binding, proof


@contextmanager
def lab_locks(r, tag):
    """Shared D2 lab lock order, never create or re-ACL a missing device."""
    lab_anchor(r)
    with ExitStack() as guard:
        life = guard.enter_context(
            closing(NativeLifetime(r.lock_path, exclusive=True, existing_only=True))
        )
        db = guard.enter_context(closing(session(r)))
        for key in (MODE_KEY, GPU_KEY, tag):
            require(db.execute("SELECT pg_try_advisory_lock(%s,%s)", key).fetchone()[0], "PG_BUSY")
        device = guard.enter_context(closing(DeviceHandle(r.gpu_path)))
        require(device.acquire(existing_only=True), "DEVICE_BUSY")

        def verify():
            life.verify()
            require(physical_identity(life, device) == physical, "DEVICE_CHANGED")

        physical = physical_identity(life, device)
        verify()
        yield (
            {
                "lifetime": list(life.file_id()),
                "physical": physical,
                "database": database_identity(db),
                "registration": [str(r.gpu_path), socket.gethostname()],
            },
            {"pid": db.info.backend_pid, "lifetime": life.handle, "physical": device.handle},
            db,
            verify,
        )


def check_session(db, binding, proof, tag, role):
    require(
        set(proof) == {"pid", "lifetime", "physical"}
        and all(type(x) is int and 0 < x < 2**63 for x in proof.values()),
        "BAD_LOCK_PROOF",
    )
    require(database_identity(db) == binding["database"], "DATABASE_CHANGED")
    require(registration(db) == tuple(binding["registration"]), "RESOURCE_REGISTRATION_CHANGED")
    rows = db.execute(
        """SELECT classid::bigint,objid::bigint FROM pg_locks
        JOIN pg_stat_activity USING(pid)
        WHERE pid=%s AND usename=%s AND datname=current_database()
        AND locktype='advisory' AND granted AND mode='ExclusiveLock'
        AND objsubid=2 AND database=(SELECT oid FROM pg_database WHERE datname=current_database())""",
        (proof["pid"], role),
    ).fetchall()
    require(set(rows) == {MODE_KEY, GPU_KEY, tag}, "SESSION_LOCK_PROOF")


def attest(job, actor, images, db, binding, proof, tag):
    """Check the pinned process handles and advisory locks from outside the child."""
    job.check_member(actor)
    actor.verify_image(images)
    check_session(db, binding, proof, tag, "d2_probe")
    k = job.api
    duplicate = declare(
        k,
        "DuplicateHandle",
        [w.HANDLE, w.HANDLE, w.HANDLE, c.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD],
    )
    # The pinned actor must remain alive through opening the duplicate-rights handle.
    process = k.OpenProcess(0x40, False, actor.pid)
    require(process, "HANDLE_ACCESS")
    try:
        job.check_member(actor)
        for key in ("lifetime", "physical"):
            local = w.HANDLE()
            require(
                duplicate(process, proof[key], w.HANDLE(-1), c.byref(local), 0, False, 2),
                "HANDLE_DUPLICATION",
            )
            try:
                # BY_HANDLE_FILE_INFORMATION, including volume serial and file index.
                info = (w.DWORD * 13)()
                get = declare(k, "GetFileInformationByHandle", [w.HANDLE, w.LPVOID])
                require(
                    get(local, info)
                    and not info[0] & 0x400
                    and [info[7], info[11], info[12]] == binding[key],
                    "FILE_IDENTITY",
                )
            finally:
                k.CloseHandle(local)
    finally:
        k.CloseHandle(process)
    job.check_tree(job.launcher, actor)


def rehearse(r, *, images, script_digest, console_digest=None, timeout=12, observe=None):
    """Pinned test bootstrap only. No user commands or inherited launch environment."""
    require(0 < timeout <= 30, "TIMEOUT_POLICY")
    identity = lab_identity(r)
    end = time.monotonic() + timeout
    script = Path(__file__).with_name("handoff_probe.py")
    require(digest(script) == script_digest, "BOOTSTRAP_DIGEST")
    channel, generation, manager = uuid4(), uuid4(), uuid4()
    tag = (1279476552, manager.int % 2147483647)
    sid = current_sid()
    path = r.authority_path.parent / "start.pending.json"
    env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP") if k in os.environ}
    with ExitStack() as stack:
        supervisor = stack.enter_context(closing(Peer(os.getpid())))
        descriptor = stack.enter_context(closing(Descriptor(sid, [sid])))
        pipe = stack.enter_context(
            closing(BootstrapPipe.server(channel, descriptor, 1, first=True))
        )
        job = stack.enter_context(closing(SuspendedJob(identity["installation"], generation)))
        owner = stack.enter_context(ExitStack())
        with authority_transaction(r):
            r._recovery_fence()
            binding, parent_proof = owner.enter_context(exclusive(r, tag))
            require(lab_identity(r) == identity, "REGISTRATION_CHANGED")
            ledger = protected_read(r.authority_path)
            require(not ledger["recovery_required"], "NEW_LAB_ONLY")
            ledger["start_pending"] = str(generation)
            protected_atomic(r.authority_path, ledger)
        entry = dict(
            schema=1,
            purpose="cpu-rehearsal",
            state="START_PENDING",
            **identity,
            supervisor_generation=str(generation),
            supervisor=supervisor.record(),
            job=job.name,
            locks=binding,
            bootstrap_sha256=script_digest,
        )
        protected_create(path, entry)

        def check():
            remaining(end)
            require(
                lab_identity(r) == identity
                and protected_read(r.authority_path) == ledger
                and protected_read(path) == entry
                and digest(script) == script_digest,
                "PERSISTED_BINDING_CHANGED",
            )

        def mark(state, **fields):
            check()
            entry.update(state=state, **fields)
            protected_atomic(path, entry)
            check()
            if observe:
                observe(state, job)
            check()

        try:
            launcher = job.prepare_suspended(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(script),
                    str(channel),
                    str(supervisor.pid),
                    str(supervisor.creation),
                ],
                env,
            )
            launcher.verify_image(images)
            mark(
                "SUSPENDED",
                launcher=launcher.record(),
                launcher_sha256=image_digest(launcher.image()),
            )

            def registered(record):
                check()
                return record == entry["launcher"] and entry["state"] == "SUSPENDED"

            job.resume(registered)
            pipe.connect(end)
            actor = stack.enter_context(closing(pipe.peer(True)))
            job.check_member(actor)
            actor.verify_image(images)
            require(actor.sid == sid and receive(pipe, end) == actor.record(), "BOOTSTRAP_PEER")
            mark(
                "IDENTIFIED",
                actor=actor.record(),
                console=job.pin_console(actor, console_digest),
                actor_sha256=image_digest(actor.image()),
                manager_generation=str(manager),
            )
            with closing(session(r)) as monitor:
                check_session(monitor, binding, parent_proof, tag, "d2_admin")
                job.check_tree(launcher, actor)
                owner.close()
                mark("TRANSFERRING")
                require(
                    registration(monitor) == tuple(binding["registration"]),
                    "RESOURCE_REGISTRATION_CHANGED",
                )
                job.check_tree(launcher, actor)
                send(
                    pipe,
                    {
                        "root": str(r.path.parent),
                        "generation": str(manager),
                        "tag": tag,
                        "binding": binding,
                        "identity": identity,
                    },
                    end,
                )
                reply = receive(pipe, end)
                require(
                    set(reply) == {"generation", "proof"} and reply["generation"] == str(manager),
                    "GENERATION_MISMATCH",
                )
                proof = reply["proof"]
                attest(job, actor, images, monitor, binding, proof, tag)
                mark("REGISTERED", backend=proof["pid"])
                attest(job, actor, images, monitor, binding, proof, tag)
                send(pipe, {"stop": str(manager)}, end)
                require(receive(pipe, end) == {"stopped": str(manager)}, "NO_ACK")
                remaining(end)
            job.drain()
            with exclusive(r, tag) as (after, _):
                require(after == binding, "PROTECTION_NOT_REACQUIRED")
                mark("PROBE_STOPPED")
        except BaseException:
            try:
                job.drain()
            finally:
                # Keep the original registration and any evidence of tampering.
                protected_create(path.with_name("start.denied.json"), {**entry, "state": "DENIED"})
            raise
        return entry
