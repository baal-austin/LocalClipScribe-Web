"""Spool untrusted public media privately. Only bounded audio leaves the server."""
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

MAX_MEDIA = 2 * 1024**3
MAX_AUDIO = 64 * 1024**2
MAX_SECONDS = 7200


class MediaFailure(Exception):
    pass


class ExtractedAudio(bytes):
    """AAC in an M4A container."""


def _run(args, timeout):
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, check=True, timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except subprocess.TimeoutExpired:
        raise MediaFailure("media timeout") from None
    except (OSError, subprocess.CalledProcessError):
        raise MediaFailure("media conversion failed") from None


def extract_file(source):
    if source.stat().st_size > MAX_MEDIA:
        raise MediaFailure("media too large")
    probe = os.getenv("FFPROBE_PATH") or "ffprobe"
    encoder = os.getenv("FFMPEG_PATH") or str(Path(probe).with_name("ffmpeg" + Path(probe).suffix))
    output = source.with_name("extracted.m4a")
    # No manifest demuxers, remote protocols, or external MOV references.
    options = ["-v", "error", "-protocol_whitelist", "file",
               "-format_whitelist", "mov,mp3,wav,ogg,flac,aac,opus,matroska,webm",
               "-i", str(source)]
    raw = _run([probe, "-show_entries", "format=duration", "-of", "csv=p=0", *options], 25)
    try:
        duration = float(raw)
    except ValueError:
        raise MediaFailure("media conversion failed") from None
    if not math.isfinite(duration) or duration <= 0:
        raise MediaFailure("media conversion failed")
    if duration > MAX_SECONDS:
        raise MediaFailure("media too long")
    _run([encoder, "-nostdin", "-threads", "1", *options, "-map", "0:a:0",
          "-vn", "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1",
          "-ac", "1", "-ar", "24000", "-c:a", "aac", "-b:a", "48k",
          "-threads", "1", "-movflags", "+faststart", "-fs", str(MAX_AUDIO), str(output)], 150)
    if not 0 < output.stat().st_size < MAX_AUDIO:
        raise MediaFailure("media conversion failed")
    return ExtractedAudio(output.read_bytes())


def spool(chunks, expected=0):
    if expected > MAX_MEDIA or expected < 0:
        raise MediaFailure("media too large")
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="lcs-media-") as folder:
        source = Path(folder) / "input.bin"
        total = 0
        with source.open("xb") as stream:
            for chunk in chunks:
                if time.monotonic() - started > 300:
                    raise MediaFailure("media timeout")
                if total + len(chunk) > MAX_MEDIA:
                    raise MediaFailure("media too large")
                if total // 16777216 != (total + len(chunk)) // 16777216 or total == 0:
                    if shutil.disk_usage(folder).free < 512 * 1024**2 + max(expected-total, len(chunk)):
                        raise MediaFailure("media disk full")
                stream.write(chunk)
                total += len(chunk)
        if not total or (expected and total != expected):
            raise MediaFailure("media incomplete")
        return extract_file(source)
