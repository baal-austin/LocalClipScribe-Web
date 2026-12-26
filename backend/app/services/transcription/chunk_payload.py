import hashlib
import json
import wave
from dataclasses import asdict
from pathlib import Path

from app.core.domain import Segment, TranscriptOrigin, TranscriptResult
from app.services.transcription.transcript_quality import validate_transcript


def file_digest(path: Path, ctx):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            ctx.checkpoint()
            digest.update(block)
    return digest.hexdigest()


def plan_digest(source, engine, model_version, options, chunk_seconds, ctx, model_fingerprint=None):
    if not isinstance(model_fingerprint, str) or len(model_fingerprint) != 64 or any(c not in "0123456789abcdef" for c in model_fingerprint):
        raise ValueError("reusable plans require a SHA-256 model/runtime fingerprint")
    payload = {
        "schema": 2, "model_fingerprint": model_fingerprint,
        "source_sha256": file_digest(source, ctx), "engine": engine,
        "model_version": model_version, "options": asdict(options),
        "splitter": "pcm16k-tail-merge10-v1", "chunk_seconds": chunk_seconds,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True,
        separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def publish_chunk(ctx, plan, ordinal, chunk, result):
    if ctx.on_chunk is None or plan is None:
        return
    ctx.checkpoint()
    validate_transcript(result)
    if result.origin != TranscriptOrigin.ASR or result.duration_ms != chunk.duration_ms:
        raise ValueError("invalid ASR checkpoint")
    if result.segments_valid and (
        "".join(result.text.split()) !=
        "".join("".join(s.text.split()) for s in result.segments)
    ):
        raise ValueError("checkpoint text and timeline disagree")
    with wave.open(str(chunk.path), "rb") as wav:
        frames = wav.getnframes()
        digest = hashlib.sha256()
        remaining = frames
        while remaining:
            ctx.checkpoint()
            take = min(remaining, 65536)
            data = wav.readframes(take)
            if len(data) != take * 2:
                raise ValueError("truncated checkpoint PCM")
            digest.update(data)
            remaining -= take
    payload = asdict(result)
    payload["origin"] = result.origin.value
    payload["segments"] = list(payload["segments"])
    ctx.on_chunk(plan, ordinal, digest.hexdigest(), chunk.offset_ms * 16, frames, payload)
    ctx.checkpoint()


def pcm_identity(chunk, ctx):
    with wave.open(str(chunk.path), "rb") as stream:
        frames = stream.getnframes()
        digest = hashlib.sha256()
        remaining = frames
        while remaining:
            ctx.checkpoint()
            take = min(remaining, 65536)
            data = stream.readframes(take)
            if len(data) != take * 2:
                raise ValueError("truncated checkpoint PCM")
            digest.update(data)
            remaining -= take
    return digest.hexdigest(), chunk.offset_ms * 16, frames


def load_chunk(ctx, plan, ordinal, chunk, model_version):
    if plan is None or ctx.load_chunk is None:
        return None
    identity = pcm_identity(chunk, ctx)
    payload = ctx.load_chunk(plan, ordinal, *identity)
    ctx.checkpoint()
    if payload is None:
        return None
    if not isinstance(payload, dict) or set(payload) != {
        "text", "origin", "language", "duration_ms", "model_version", "segments", "segments_valid"
    }:
        raise ValueError("invalid checkpoint structure")
    if (not isinstance(payload["text"], str) or type(payload["segments_valid"]) is not bool
            or type(payload["duration_ms"]) is not int
            or not isinstance(payload["segments"], list)
            or len(payload["segments"]) > 100000
            or payload["language"] is not None and not isinstance(payload["language"], str)):
        raise ValueError("invalid checkpoint fields")
    result = TranscriptResult(**dict(payload, origin=TranscriptOrigin(payload["origin"]),
        segments=tuple(Segment(**s) for s in payload["segments"])))
    validate_transcript(result)
    if (result.origin != TranscriptOrigin.ASR or result.model_version != model_version
            or result.duration_ms != chunk.duration_ms):
        raise ValueError("checkpoint metadata mismatch")
    if result.segments_valid and "".join(result.text.split()) != "".join(
        "".join(s.text.split()) for s in result.segments
    ):
        raise ValueError("checkpoint text and timeline disagree")
    return result
