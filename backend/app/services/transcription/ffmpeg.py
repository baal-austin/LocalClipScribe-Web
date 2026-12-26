"""Bounded local PCM normalization; not an untrusted-media sandbox."""
import os
import tempfile
import wave
from pathlib import Path

from app.core.provider_errors import ProviderError, ProviderErrorCode
from app.services.transcription.subprocess_runner import run_process

SAMPLE_RATE = 16000
FRAME_BYTES = 2


def inspect_pcm(path: Path, max_seconds: int) -> int:
    """Check actual frame bytes, not merely the duration declared in the header."""
    try:
        with wave.open(str(path), "rb") as wav:
            frames = wav.getnframes()
            if (wav.getframerate() != SAMPLE_RATE or wav.getnchannels() != 1
                    or wav.getsampwidth() != FRAME_BYTES or wav.getcomptype() != "NONE"
                    or not 0 < frames <= max_seconds * SAMPLE_RATE):
                raise ValueError
            remaining = frames
            while remaining:
                count = min(remaining, 65536)
                if len(wav.readframes(count)) != count * FRAME_BYTES:
                    raise ValueError
                remaining -= count
            return (frames * 1000 + SAMPLE_RATE - 1) // SAMPLE_RATE
    except (OSError, EOFError, wave.Error, ValueError):
        raise ProviderError(ProviderErrorCode.INVALID_MEDIA) from None


async def convert_audio(source: Path, output: Path, executable: str, ctx,
                        *, max_seconds: int = 7200, runner=run_process) -> int:
    if type(max_seconds) is not int or max_seconds <= 0:
        raise ValueError("invalid duration limit")
    if source.resolve() == output.resolve() or output.exists() or output.is_symlink():
        raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
    ctx.progress("converting")
    # Work in a private temporary directory on the destination filesystem.
    # Never publish partially decoded audio or replace an existing destination.
    with tempfile.TemporaryDirectory(prefix=".pcm-", dir=output.parent) as directory:
        staged = Path(directory) / "audio.wav"
        await runner([
            executable, "-nostdin", "-v", "error", "-xerror", "-n",
            "-protocol_whitelist", "file,pipe",
            "-i", str(source), "-map", "0:a:0", "-vn", "-sn", "-dn",
            "-map_metadata", "-1", "-map_chapters", "-1",
            "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le",
            "-t", str(max_seconds + 1), "-f", "wav", str(staged),
        ], ctx)
        ctx.checkpoint()
        duration = inspect_pcm(staged, max_seconds)
        ctx.checkpoint()
        try:
            os.link(staged, output)
        except OSError:
            raise ProviderError(ProviderErrorCode.INVALID_MEDIA) from None
        return duration
