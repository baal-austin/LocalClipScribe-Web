"""Public build: read-only telemetry. Private machine registration is not shipped."""
import os
import subprocess
from pathlib import Path


def smi(query):
    if query not in ("--query-gpu=name,memory.total,memory.free", "--query-gpu=uuid,memory.free"):
        raise ValueError("Unsupported sensor")
    return subprocess.check_output(
        [str(Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/nvidia-smi.exe"),
         query, "--format=csv,noheader"], text=True, timeout=8,
    ).strip()


def connect():
    raise RuntimeError("No registered device controller in this public build")


class SingleRegistry:
    def __init__(self):
        raise RuntimeError("No registered device controller in this public build")
