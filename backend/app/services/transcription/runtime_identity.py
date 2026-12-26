"""Content-based model/runtime identities; no name-only checkpoint reuse."""

import hashlib
import json
import os
import shutil
import re
import time
from app.workers.resource_metrics import record
import subprocess
import sys
import importlib.metadata
from pathlib import Path


def canonical_digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def digest_file(path, ctx=None):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            if ctx is not None:
                ctx.checkpoint()
            h.update(block)
    return h.hexdigest()


def whisper_identity(model, executable, version, ctx):
    started = time.monotonic()
    exe = Path(shutil.which(executable) or executable).resolve(strict=True)
    query = subprocess.run(
        [str(exe), "--version"],
        capture_output=True,
        text=True,
        timeout=10,
        **(ctx.gpu_guard.child_options() if ctx.gpu_guard else {}),
    )
    ctx.checkpoint()
    match = re.search(r"whisper\.cpp version:\s*(\S+)", query.stdout + "\n" + query.stderr)
    if query.returncode != 0 or not match:
        raise ValueError("cannot read actual whisper.cpp version")
    actual_version = match.group(1)
    if version and version != actual_version:
        raise ValueError("configured whisper.cpp version differs from actual executable")
    device = subprocess.run(
        ["nvidia-smi", "--query-gpu=uuid,driver_version", "--format=csv,noheader"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    if device.returncode != 0 or not device.stdout.strip():
        raise ValueError("cannot attest actual CUDA device")
    backends = (
        sorted(exe.parent.glob("*.dll")) if os.name == "nt" else sorted(exe.parent.glob("*.so*"))
    )
    if not any("cuda" in p.name.lower() for p in backends):
        raise ValueError("CUDA backend file is required")
    payload = dict(
        schema=1,
        engine="whisper",
        model=digest_file(model, ctx),
        executable=str(exe),
        executable_sha256=digest_file(exe, ctx),
        version=actual_version,
        cuda_device=device.stdout.strip().splitlines()[0],
        backends={str(p.resolve()): digest_file(p, ctx) for p in backends},
        configuration={
            "use_gpu": True,
            "device": 0,
            "flash_attention": "default",
            "environment": {
                name: os.environ.get(name)
                for name in (
                    "CUDA_VISIBLE_DEVICES",
                    "CUDA_DEVICE_ORDER",
                    "GGML_CUDA_FORCE_MMQ",
                    "GGML_CUDA_FORCE_CUBLAS",
                    "GGML_CUDA_ENABLE_UNIFIED_MEMORY",
                    "GGML_CUDA_DISABLE_GRAPHS",
                    "OMP_NUM_THREADS",
                )
            },
        },
    )

    identity = canonical_digest(payload)

    record(
        "runtime_identity",
        engine="whisper",
        seconds=time.monotonic() - started,
        sha256=identity,
        manifest=payload,
    )
    return identity


def paraformer_identity(manifest_path, runner, python, ctx, *, runtime_query=None):
    started = time.monotonic()
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    roots = manifest["models"]
    if set(roots) != {"asr", "vad", "punc"}:
        raise ValueError("ASR, VAD and punctuation model paths required")
    files = {}
    for role, root in roots.items():
        path = Path(root)
        if not path.is_absolute() or not path.is_dir():
            raise ValueError("absolute actual model directories required")
        listed = sorted(p for p in path.rglob("*") if p.is_file())
        if not any(p.suffix in (".pt", ".bin", ".onnx", ".safetensors") for p in listed):
            raise ValueError("actual model weights not found: " + role)
        if not any(p.suffix in (".yaml", ".json", ".yml") for p in listed):
            raise ValueError("model configuration not found: " + role)
        for p in listed:
            files[str(p.resolve())] = digest_file(p, ctx)
    if digest_file(runner, ctx) != manifest["runner_sha256"]:
        raise ValueError("Runner differs from audited manifest")
    expected = manifest["files"]
    expected = {str(Path(k).resolve()): v for k, v in expected.items()}
    if files != expected:
        raise ValueError("model manifest no longer matches actual files")
    code = (
        "import sys,json;sys.path.insert(0,"
        + repr(str(Path(__file__).resolve().parents[3]))
        + ");from app.services.transcription.runtime_identity import runtime_record;"
        "print(json.dumps(runtime_record()))"
    )
    query = None
    if runtime_query is None:
        query = subprocess.run(
            [str(python), "-c", code], capture_output=True, text=True, timeout=30,
            **(ctx.gpu_guard.child_options() if ctx.gpu_guard else {}),
        )
    ctx.checkpoint()
    if query is not None and query.returncode != 0:
        raise ValueError("cannot attest actual Paraformer runtime")
    actual = runtime_query() if runtime_query is not None else json.loads(query.stdout.strip().splitlines()[-1])
    if actual != manifest["runtime"]:
        raise ValueError("Paraformer runtime differs from audited manifest")
    payload = dict(
        schema=1,
        engine="paraformer",
        models={k: str(Path(v).resolve()) for k, v in roots.items()},
        files=files,
        runner_sha256=digest_file(runner, ctx),
        python_sha256=digest_file(python, ctx),
        runtime=manifest["runtime"],
        decode={
            "device": "cuda",
            "sentence_timestamp": True,
            "batch_size_s": 300,
            "disable_update": True,
        },
    )
    shared_engine = Path(runner).with_name('paraformer_engine.py')
    if shared_engine.exists():
        engine_sha = digest_file(shared_engine, ctx)
        if manifest.get('engine_sha256', engine_sha) != engine_sha:
            raise ValueError('shared CUDA engine differs from audited manifest')
        payload['engine_sha256'] = engine_sha
    identity = canonical_digest(payload)
    record(
        "runtime_identity",
        engine="paraformer",
        seconds=time.monotonic() - started,
        sha256=identity,
        manifest=payload,
    )
    return identity


def runtime_record():
    if os.name == "nt":
        import ctypes

        for name in ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vcruntime140_1.dll"):
            ctypes.WinDLL(str(Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32" / name))
    import torch

    if not torch.cuda.is_available():
        raise ValueError("CUDA required; CPU fallback forbidden")
    return dict(
        python=sys.version,
        executable=str(Path(sys.executable).resolve()),
        funasr=importlib.metadata.version("funasr"),
        torch=torch.__version__,
        cuda=torch.version.cuda,
        device=torch.cuda.get_device_name(0),
        device_index=torch.cuda.current_device(),
        device_uuid=str(getattr(torch.cuda.get_device_properties(0), "uuid", None)),
        visible_devices=os.environ.get("CUDA_VISIBLE_DEVICES"),
    )


def create_paraformer_manifest(models, runner, output):
    files = {}
    for root in models.values():
        for p in sorted(Path(root).resolve().rglob("*")):
            if p.is_file():
                files[str(p)] = digest_file(p)
    payload = dict(
        models={k: str(Path(v).resolve()) for k, v in models.items()},
        files=files,
        runtime=runtime_record(),
        runner_sha256=digest_file(runner),
    )
    shared_engine = Path(runner).with_name('paraformer_engine.py')
    if shared_engine.exists():
        payload['engine_sha256'] = digest_file(shared_engine)
    Path(output).write_text(json.dumps(payload, sort_keys=True, indent=2), encoding="utf-8")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    for name in ("asr", "vad", "punc", "runner", "output"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    create_paraformer_manifest(
        {k: getattr(args, k) for k in ("asr", "vad", "punc")}, args.runner, args.output
    )
