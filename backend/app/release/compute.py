"""Local operator preferences. These never grant device authority."""
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

Mode = Literal["auto", "gpu", "cpu", "off"]
PROFILE = None


class Policy(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    gpu: bool
    priority: Literal["auto", "prefer"]
    paraformer: Literal["gpu", "off"]
    whisper: Mode
    qwen: Mode

    def mode(self, name):
        mode = getattr(self, name)
        if mode == "off" or self.gpu:
            return mode
        return "off" if name == "paraformer" else "cpu"

    def permits(self, name, device):
        return self.mode(name) in ("auto", device)


DEFAULT = Policy(gpu=True, priority="auto", paraformer="gpu", whisper="auto", qwen="auto")
SAFE = Policy(gpu=False, priority="auto", paraformer="off", whisper="cpu", qwen="cpu")


def configure(home):
    global PROFILE
    PROFILE = home / "compute.json"


def read(path):
    if path is None:
        return DEFAULT
    try:
        return Policy.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return DEFAULT
    except (OSError, ValidationError):
        return SAFE


def current():
    return read(PROFILE)


def save(path, policy):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        out.write(policy.model_dump_json().encode())
        out.flush()
        os.fsync(out.fileno())
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
