"""One-shot CPU lock witness. There is deliberately no model or execution callback."""

import os
import sys
import time
from contextlib import closing
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import psycopg

from app.manager_ipc.handoff import BootstrapPipe, exclusive, lab_identity, receive, require, send
from app.manager_ipc.winpipe import Peer, current_sid, image_digest
from app.workers.manager_modes import ModeRegistry
from app.workers.mode_authority import protected_read


def witness(channel, pid, creation):
    end = time.monotonic() + 30
    with (
        closing(BootstrapPipe.client(channel, 5)) as pipe,
        closing(pipe.peer(False)) as parent,
        closing(Peer(os.getpid())) as me,
    ):
        require(
            parent.record() == {"pid": int(pid), "creation": int(creation), "sid": current_sid()},
            "SUPERVISOR_IDENTITY",
        )
        send(pipe, me.record(), end)
        request = receive(pipe, end)
        root = Path(request["root"])
        admin = root / "lab-installation-admin"
        generation = request["generation"]

        def confirm(state):
            manifest = protected_read(admin / "start.pending.json")
            require(
                parent.alive()
                and manifest["supervisor"] == parent.record()
                and manifest["actor"] == me.record()
                and manifest["manager_generation"] == generation
                and manifest["purpose"] == "cpu-rehearsal"
                and manifest["state"] == state
                and manifest["actor_sha256"] == image_digest(me.image())
                and manifest["locks"] == request["binding"]
                and protected_read(admin / "authority.json")["start_pending"]
                == manifest["supervisor_generation"],
                "PENDING_REGISTRATION",
            )

        confirm("TRANSFERRING")
        db = request["binding"]["database"]

        def connect():
            return psycopg.connect(
                host="127.0.0.1",
                port=db["port"],
                dbname=db["database"],
                user="d2_probe",
                password=protected_read(admin / "probe.json")["password"],
                connect_timeout=2,
            )

        r = ModeRegistry(connect, root / "mode.json", root / "fixture.lock", _laboratory=True)
        require(lab_identity(r) == request["identity"], "BOOTSTRAP_INSTALLATION")
        with exclusive(r, tuple(request["tag"])) as (binding, proof):
            require(binding == request["binding"], "LOCK_OBJECT_CHANGED")
            confirm("TRANSFERRING")
            send(pipe, {"generation": generation, "proof": proof}, end)
            require(receive(pipe, end) == {"stop": generation}, "STOP_ONLY")
            confirm("REGISTERED")
        send(pipe, {"stopped": generation}, end)
        # Wait for supervisor to close its private channel before exiting.
        pipe.read_exact(1, end)


if __name__ == "__main__":
    witness(*sys.argv[1:])
