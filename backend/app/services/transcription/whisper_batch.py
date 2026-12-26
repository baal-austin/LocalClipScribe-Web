"""Version-pinned CLI file-loop completion boundaries, never file-size polling."""

import asyncio
import ctypes
import os
import re
import signal
import subprocess
import time
from pathlib import Path

from app.core.provider_errors import ProviderError, ProviderErrorCode
from app.services.transcription.paraformer_session import WindowsTaskJob
from app.workers.resource_metrics import gpu_sample, record

PROTOCOL = "whisper-cli-1.9.6-next-file-v1"


async def run_batch(command, paths, ctx, completed, *, chunk_timeout=600, init_timeout=120):
    """Next file starts only after previous output streams have closed in 1.9.6.

    The final file additionally requires a successful process exit. stdout is
    discarded (it contains private text); stderr is drained and parsed as metadata.
    """
    if os.name != "nt":
        raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
    process = None
    job = WindowsTaskJob()
    reader = sampler = None
    events = asyncio.Queue(maxsize=100)
    samples = []
    loads = 0
    gpu = False
    load_seconds = None
    started = time.monotonic()
    paths = [str(Path(p).resolve()) for p in paths]

    async def drain():
        nonlocal loads, gpu, load_seconds
        count = 0
        saw_gpu_flag = saw_backend = False
        try:
            while line := await process.stderr.readline():
                if len(line) > 65536:
                    raise ValueError("oversized CLI metadata")
                text = line.decode("utf-8", errors="strict").rstrip()
                if text.strip() == "whisper_model_load: loading model":
                    loads += 1
                saw_gpu_flag |= bool(re.search(r"use gpu\s*=\s*1", text))
                saw_backend |= "using CUDA0 backend" in text
                gpu = saw_gpu_flag and saw_backend
                match = re.match(r"main: processing '(.+)' \(", text)
                if match:
                    if count >= len(paths) or str(Path(match[1]).resolve()) != paths[count]:
                        raise ValueError("unexpected CLI file order")
                    if not gpu or loads != 1:
                        raise ValueError("single CUDA model context required")
                    await events.put(("start", count, time.monotonic()))
                    count += 1
                match = re.search(r"load time\s*=\s*([0-9.]+) ms", text)
                if match:
                    load_seconds = float(match[1]) / 1000
            code = await process.wait()
            await events.put(("exit", (code, count), time.monotonic()))
        except (OSError, UnicodeError, ValueError, asyncio.LimitOverrunError) as exc:
            await events.put(("error", type(exc).__name__, time.monotonic()))
            # Keep the pipe draining while the owner terminates the failed child.
            while await process.stderr.read(65536):
                pass

    async def sample():
        while True:
            value = await asyncio.to_thread(gpu_sample)
            if value:
                samples.append(value)
            await asyncio.sleep(0.5)

    try:
        ctx.checkpoint()
        options = ctx.gpu_guard.child_options() if ctx.gpu_guard else {}
        if os.name == "nt":
            options["creationflags"] = 4  # CREATE_SUSPENDED: isolate before native code runs.
        else:
            options["start_new_session"] = True
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            limit=65537,
            **options,
        )
        if os.name == "nt":
            job.assign(process.pid, process.pid)
            kernel = job.api
            handle = kernel.OpenProcess(0x0800, False, process.pid)
            if not handle:
                raise OSError("cannot resume isolated model")
            try:
                nt = ctypes.WinDLL("ntdll")
                nt.NtResumeProcess.argtypes = [ctypes.c_void_p]
                if nt.NtResumeProcess(handle) != 0:
                    raise OSError("cannot resume isolated model")
            finally:
                kernel.CloseHandle(handle)
        record("whisper_batch_started", child_pid=process.pid, protocol=PROTOCOL)
        reader = asyncio.create_task(drain())
        if os.environ.get("LCS_RESOURCE_METRICS"):
            sampler = asyncio.create_task(sample())
        previous = None
        deadline = time.monotonic() + init_timeout
        while True:
            ctx.checkpoint()
            if time.monotonic() >= deadline:
                raise ProviderError(ProviderErrorCode.DEADLINE_EXCEEDED)
            try:
                kind, value, timestamp = await asyncio.wait_for(events.get(), 0.1)
            except TimeoutError:
                continue
            if kind == "error":
                raise ProviderError(ProviderErrorCode.INVALID_RESULT)
            if kind == "start":
                if previous is not None:
                    index, began = previous
                    completed(index)
                    record(
                        "whisper_chunk_closed",
                        child_pid=process.pid,
                        chunk_index=index,
                        chunk=Path(paths[index]).name,
                        seconds=timestamp - began,
                        boundary="next-file",
                    )
                previous = value, timestamp
                record(
                    "whisper_chunk_started",
                    child_pid=process.pid,
                    chunk_index=value,
                    chunk=Path(paths[value]).name,
                    model_load_count=loads,
                    device="cuda",
                )
                deadline = time.monotonic() + chunk_timeout
                continue
            code, count = value
            if code != 0 or count != len(paths) or previous is None or loads != 1 or not gpu:
                raise ProviderError(ProviderErrorCode.INVALID_RESULT)
            ctx.checkpoint()
            completed(previous[0])
            record(
                "whisper_chunk_closed",
                child_pid=process.pid,
                chunk_index=previous[0],
                chunk=Path(paths[previous[0]]).name,
                seconds=timestamp - previous[1],
                boundary="successful-exit",
            )
            break
    finally:
        if process is not None:
            if process.returncode is None:
                if os.name == "nt":
                    job.close()
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                else:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                await asyncio.wait_for(process.wait(), 10)
            record(
                "whisper_batch_closed",
                child_pid=process.pid,
                returncode=process.returncode,
                model_load_count=loads,
                model_load_seconds=load_seconds,
                device="cuda" if gpu else None,
                seconds=time.monotonic() - started,
                gpu_total_sample_peak_mib=max((x[0] for x in samples), default=None),
                gpu_util_sample_peak=max((x[1] for x in samples), default=None),
            )
        job.close()
        for task in (reader, sampler):
            if task and not task.done():
                task.cancel()
        await asyncio.gather(*(t for t in (reader, sampler) if t), return_exceptions=True)
