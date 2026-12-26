"""Bounded FFprobe inspection for uploaded media before it enters the job queue."""
import asyncio
import json
import math
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.core.execution import ExecutionContext
from app.core.provider_errors import ProviderError, ProviderErrorCode

_MAX_PROBE_OUTPUT = 1024 * 1024


@dataclass(frozen=True, slots=True)
class MediaInfo:
    duration_ms: int
    format_name: str
    audio_codec: str
    video_codec: str | None
    width: int | None
    height: int | None
    sample_rate: int | None
    channels: int | None


async def _capture(command: list[str], ctx: ExecutionContext) -> bytes:
    ctx.checkpoint()
    try:
        process = await asyncio.create_subprocess_exec(
            *command, stdin=subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"} if os.name=="posix" else {
                k:v for k,v in os.environ.items()
                if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP"}
            },
        )
    except OSError:
        raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE) from None

    output = bytearray()
    try:
        assert process.stdout is not None
        while True:
            ctx.checkpoint()
            try:
                chunk = await asyncio.wait_for(process.stdout.read(65536), timeout=0.2)
            except TimeoutError:
                continue
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > _MAX_PROBE_OUTPUT:
                raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
        while process.returncode is None:
            ctx.checkpoint()
            try:
                await asyncio.wait_for(process.wait(), timeout=0.2)
            except TimeoutError:
                continue
        ctx.checkpoint()
        if process.returncode != 0:
            raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
        return bytes(output)
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


def _positive_int(value) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number > 0 else None


def parse_probe(payload: bytes, *, file_size: int, max_seconds: int = 7200) -> MediaInfo:
    if type(file_size) is not int or file_size <= 0 or max_seconds <= 0:
        raise ValueError("invalid probe limits")
    try:
        data = json.loads(payload)
        fmt = data["format"]
        streams = data["streams"]
        if not isinstance(fmt, dict) or not isinstance(streams, list):
            raise TypeError
        duration = float(fmt["duration"])
        if not math.isfinite(duration) or duration <= 0 or duration > max_seconds:
            raise ValueError
        reported_size = _positive_int(fmt.get("size"))
        if reported_size is not None and reported_size != file_size:
            raise ValueError
        audio = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None)
        if audio is None or not isinstance(audio.get("codec_name"), str) or not audio["codec_name"].strip():
            raise ValueError
        video = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
        fmt_name = fmt.get("format_name")
        if not isinstance(fmt_name, str) or not fmt_name.strip():
            raise ValueError
        width = _positive_int(video.get("width")) if video else None
        height = _positive_int(video.get("height")) if video else None
        return MediaInfo(
            duration_ms=max(1, round(duration * 1000)),
            format_name=fmt_name[:128],
            audio_codec=audio["codec_name"][:64],
            video_codec=(video.get("codec_name")[:64]
                         if video and isinstance(video.get("codec_name"), str) else None),
            width=width,
            height=height,
            sample_rate=_positive_int(audio.get("sample_rate")),
            channels=_positive_int(audio.get("channels")),
        )
    except (KeyError, TypeError, ValueError, OverflowError, UnicodeError):
        raise ProviderError(ProviderErrorCode.INVALID_MEDIA) from None


async def probe_media(source: Path, executable: str, ctx: ExecutionContext,
                      *, max_seconds: int = 7200, runner=_capture) -> MediaInfo:
    if max_seconds <= 0:
        raise ValueError("invalid duration limit")
    try:
        file_size = source.stat().st_size
    except OSError:
        raise ProviderError(ProviderErrorCode.INVALID_MEDIA) from None
    if file_size <= 0:
        raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
    ctx.progress("validating_media")
    payload = await runner([
        executable, "-v", "error", "-protocol_whitelist", "file",
        "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,ogg,flac",
        "-show_entries",
        "format=format_name,duration,size:stream=codec_type,codec_name,width,height,sample_rate,channels",
        "-of", "json", str(source),
    ], ctx)
    return parse_probe(payload, file_size=file_size, max_seconds=max_seconds)
