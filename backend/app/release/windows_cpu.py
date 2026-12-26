"""Explicit Windows Whisper CPU fallback. No GPU runtime or device access."""

import asyncio
import hashlib
import logging
import os
from pathlib import Path

from app.release.worker import BetaQueue, heartbeat, transcribe
from app.services.storage.local import LocalStorage
from app.services.transcription.runtime_identity import canonical_digest, digest_file
from app.services.transcription.subprocess_runner import run_process
from app.services.transcription.whisper import WhisperProvider

BUNDLE = "a89b9718504d54e5f20d802103e83ee866ca2b99750f01b4a56cfca4c6bc7172"
WEIGHTS = "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69"


def provider(home, limits):
    folder = home / "whisper-cpu"
    cli = folder / "whisper-cli.exe"
    model = Path((home / "whisper-model.txt").read_text(encoding="utf-8-sig").strip())
    ffmpeg = Path(os.environ["FFPROBE_PATH"]).with_name("ffmpeg.exe")
    if not model.is_absolute() or not ffmpeg.is_absolute() or os.getenv("LCS_RESOURCE_METRICS"):
        raise ValueError("Invalid CPU configuration")

    def check():
        files = sorted(folder.iterdir())
        if (
            len(files) != 6
            or hashlib.sha256(b"".join(bytes.fromhex(digest_file(p)) for p in files)).hexdigest()
            != BUNDLE
        ):
            raise ValueError("Unverified CPU binaries")

    check()
    if digest_file(model) != WEIGHTS:
        raise ValueError("Unverified CPU model")
    identity = canonical_digest([BUNDLE, WEIGHTS, digest_file(ffmpeg), "--no-gpu"])
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")}
    env["PATH"] = str(folder) + os.pathsep + str(Path(env["SYSTEMROOT"]) / "System32")

    async def run(args, ctx):
        if args[0] == str(cli):
            check()
            args = [*args, "--no-gpu", "-t", "6"]
        elif args[0] != str(ffmpeg):
            raise ValueError("Unexpected media command")
        await run_process(args, ctx, child_env=env)

    return WhisperProvider(
        LocalStorage(home / "assets"),
        executable=str(cli),
        model_path=model,
        ffmpeg=str(ffmpeg),
        model_version="whisper-large-v3-turbo-cpu",
        max_seconds=limits.seconds,
        max_bytes=limits.megabytes * 1024**2,
        runner=run,
        runtime_identity=lambda _: identity,
    )


async def consume(connect, limits, cpu, stopped):
    from app.release.reuse import LinkedMedia

    cpu.linked = LinkedMedia("whisper-cpu")
    queue = BetaQueue(connect, limits)

    async def work():
        while not stopped():
            from app.release.local import prefer_gpu

            if await asyncio.to_thread(prefer_gpu, connect, "whisper"):
                await asyncio.sleep(1)
                continue
            claim = await asyncio.to_thread(queue.take, "upload")
            if claim:
                await transcribe(queue, cpu.storage, cpu, claim)
            else:
                await asyncio.sleep(1)

    task = asyncio.create_task(work())
    try:
        while not stopped() and not task.done():
            await asyncio.to_thread(heartbeat, connect, "local-whisper")
            await asyncio.wait([task], timeout=5)
        await task
    except Exception:  # noqa: BLE001 -- expire readiness without disabling the website
        logging.getLogger(__name__).error("Local CPU worker stopped")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
