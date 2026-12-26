"""Optional metadata-only resource telemetry; never records transcript output."""

import json
import os
import subprocess
import time
from pathlib import Path


def record(event, **values):
    path = os.environ.get("LCS_RESOURCE_METRICS")
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as f:
        f.write(json.dumps(dict(event=event, pid=os.getpid(), time=time.time(), **values)) + "\n")


def gpu_sample():
    try:
        r = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if r.returncode == 0:
            memory, utilization = map(int, r.stdout.strip().splitlines()[0].split(","))
            return memory, utilization
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None
