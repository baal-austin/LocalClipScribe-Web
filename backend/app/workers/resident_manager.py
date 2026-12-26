"""Default-off real Paraformer Manager experiment. Never imported by FastAPI."""

import json
import os
import signal
import threading
import time
from pathlib import Path

from app.manager_ipc.authorization import ClaimVerifier
from app.manager_ipc.resident_config import configuration, connection
from app.manager_ipc.resident_endpoint import ResidentEndpoint
from app.manager_ipc.resident_resource import ACK, ParaformerResourceAdapter
from app.manager_ipc.resident_runtime import ParaformerRuntime
from app.workers.manager_modes import ModeRegistry


def main():
    cfg = configuration("LCS_PARAFORMER_MANAGER_EXPERIMENT")
    if any(
        os.environ.get(k)
        for k in (
            "LCS_RESIDENT_WORKER_DATABASE_URL",
            "LCS_MANAGER_WORKER_DATABASE_URL",
            "TEST_DATABASE_URL",
            "DATABASE_URL",
            "PGPASSWORD",
        )
    ):
        raise ValueError("MANAGER_BUSINESS_CREDENTIAL_REFUSED")
    reader = connection(os.environ["LCS_RESIDENT_READER_DATABASE_URL"], "lcs_manager_reader")
    gpu = connection(os.environ["LCS_RESIDENT_GPU_DATABASE_URL"], "lcs_manager_gpu_controller")
    root = Path(cfg["runtime_root"]).resolve()
    root.mkdir(parents=True, exist_ok=True)
    adapter = ParaformerResourceAdapter(
        acknowledgement=ACK,
        python=cfg["python"],
        runner=cfg["resident_runner"],
        legacy_runner=cfg["legacy_runner"],
        manifest=cfg["manifest"],
        spool=cfg["spool"],
        model_version=cfg["model_version"],
    )
    runtime = ParaformerRuntime(
        enabled=True,
        acknowledgement=ACK,
        registry=ModeRegistry(reader, root / "mode.json", cfg["gpu_lock_path"]),
        verifier=ClaimVerifier(reader),
        journal=root / "state.journal",
        adapter=adapter,
        gpu_connect=gpu,
        idle_seconds=cfg.get("idle_seconds", 60),
    )
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    def endpoint(rt):
        return ResidentEndpoint(
            rt,
            cfg["key_path"],
            cfg["worker_sids"],
            worker_images=cfg["worker_images"],
            admin_sids=cfg.get("admin_sids", []),
            connections=4,
            requests=128,
            handshake_timeout=5,
            io_timeout=5,
        )

    def snapshot():
        value = runtime.snapshot()
        value["pid"] = os.getpid()
        temp = root / "status.tmp"
        temp.write_text(json.dumps(value), encoding="utf-8")
        deadline = time.monotonic() + 1
        while True:
            try:
                os.replace(temp, root / "status.json")
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.005)

    try:
        runtime.start(endpoint)
        snapshot()
        while (
            runtime.state not in {"STOPPED", "QUARANTINED"}
            and not stop.is_set()
            and not (root / "stop.request").exists()
        ):
            snapshot()
            stop.wait(0.2)
    finally:
        runtime.close()
        snapshot()


if __name__ == "__main__":
    main()
