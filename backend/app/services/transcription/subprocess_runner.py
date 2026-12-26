"""Bounded direct-child execution; production needs process-tree sandboxing."""

import asyncio
import json
import os
import re
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from app.core.execution import ExecutionContext
from app.core.provider_errors import ProviderError, ProviderErrorCode
from app.workers.resource_metrics import gpu_sample, record


async def run_process(command: list[str], ctx: ExecutionContext, *, child_env=None) -> None:
    ctx.checkpoint()
    started = time.monotonic()
    output = tempfile.NamedTemporaryFile(delete=False) if "--print-progress" in command else tempfile.TemporaryFile()  # noqa: SIM115 - closed on spawn error and in child cleanup
    samples = []
    next_sample = 0.0
    last_progress = -1
    next_progress = 0.0
    track_progress = (
        "--print-progress" in command
        and "--no-gpu" in command
        and ctx.gpu_guard is None
    )

    def report_progress():
        nonlocal last_progress
        with open(output.name, "rb") as reader:
            size = reader.seek(0, 2)
            reader.seek(max(0, size - 65536))
            recent = reader.read().decode("utf-8", errors="replace")
        matches = re.findall(
            r"whisper_print_progress_callback:.*?progress\s*=\s*(\d{1,3})%",
            recent,
        )
        if matches:
            percent = int(matches[-1])
            if last_progress < percent <= 100:
                ctx.progress("whisper_chunk", percent)
                last_progress = percent

    try:
        process = await asyncio.create_subprocess_exec(
            *command, env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            **(ctx.gpu_guard.child_options() if ctx.gpu_guard else {}),
            **({"start_new_session": True} if os.name != "nt" else {}),
        )
    except BaseException as exc:
        output.close()
        if "--print-progress" in command:
            Path(output.name).unlink(missing_ok=True)
        if not isinstance(exc, OSError):
            raise
        raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE) from None
    try:
        while process.returncode is None:
            ctx.checkpoint()
            if track_progress and time.monotonic() >= next_progress:
                report_progress()
                next_progress = time.monotonic() + 1.0
            if os.environ.get("LCS_RESOURCE_METRICS") and time.monotonic() >= next_sample:
                value = await asyncio.to_thread(gpu_sample)
                if value:
                    samples.append(value)
                next_sample = time.monotonic() + 0.5
            try:
                await asyncio.wait_for(process.wait(), timeout=min(0.2, ctx.deadline - ctx.clock()))
            except TimeoutError:
                continue
        ctx.checkpoint()
        if process.returncode != 0:
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
    finally:
        if process.returncode is None:
            try:
                if os.name == "nt":
                    await asyncio.to_thread(
                        subprocess.run,
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=10,
                    )
                    if process.returncode is None:
                        try:
                            process.kill()
                        except ProcessLookupError:
                            pass
                else:
                    os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()

        output.seek(0, 2)
        size = output.tell()
        output.seek(max(0, size - 262144))
        tail = output.read().decode("utf-8", errors="replace")
        output.seek(0)
        head = output.read(65536).decode("utf-8", errors="replace")
        output.close()
        if "--print-progress" in command:
            Path(output.name).unlink(missing_ok=True)
        details = {}
        for line in tail.splitlines():
            if line.startswith("LCS_METRIC "):
                try:
                    details.update(json.loads(line[len("LCS_METRIC ") :]))
                except (ValueError, TypeError):
                    pass
        match = re.search(r"load time\s*=\s*([0-9.]+) ms", tail)
        if match:
            details["model_load_seconds"] = float(match.group(1)) / 1000
        record(
            "subprocess",
            executable=Path(command[0]).name,
            chunk=next((Path(x).name for x in command if "chunk-" in x), None),
            seconds=time.monotonic() - started,
            returncode=process.returncode,
            gpu_total_sample_peak_mib=max((v[0] for v in samples), default=None),
            gpu_util_sample_peak=max((v[1] for v in samples), default=None),
            **details,
        )

        if ctx.gpu_guard and process.returncode == 0:
            if "-osrt" in command and not (
                re.search(r"use gpu\s*=\s*1", head + tail) and "CUDA0" in head + tail
            ):
                raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
            if (
                ctx.gpu_guard.engine == "paraformer"
                and "ffmpeg" not in Path(command[0]).name.lower()
                and details.get("device") != "cuda"
            ):
                raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
