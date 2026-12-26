"""Deterministic, bounded PCM WAV chunking for long-media ASR."""
import wave
from dataclasses import dataclass
from pathlib import Path

from app.core.provider_errors import ProviderError, ProviderErrorCode
from app.services.transcription.ffmpeg import SAMPLE_RATE, FRAME_BYTES


@dataclass(frozen=True)
class AudioChunk:
    path: Path
    offset_ms: int
    duration_ms: int


def split_pcm_wav(source: Path, directory: Path, *, chunk_seconds: int = 300,
                  max_chunks: int = 24, min_tail_seconds: int = 10) -> tuple[AudioChunk, ...]:
    if type(chunk_seconds) is not int or not 30 <= chunk_seconds <= 900:
        raise ValueError("chunk_seconds must be between 30 and 900")
    if type(min_tail_seconds) is not int or not 10 <= min_tail_seconds <= 30:
        raise ValueError("invalid tail minimum")
    if type(max_chunks) is not int or not 1 <= max_chunks <= 48:
        raise ValueError("invalid max_chunks")
    try:
        with wave.open(str(source), "rb") as reader:
            frames = reader.getnframes()
            if (reader.getframerate() != SAMPLE_RATE or reader.getnchannels() != 1
                    or reader.getsampwidth() != FRAME_BYTES or reader.getcomptype() != "NONE"
                    or frames <= 0):
                raise ValueError
            frames_per_chunk = chunk_seconds * SAMPLE_RATE
            count = (frames + frames_per_chunk - 1) // frames_per_chunk
            # Merge a very short final remainder into the preceding chunk. Some
            # ASR runtimes reject tails of only a few milliseconds as NO_SPEECH.
            if count > 1:
                tail_frames = frames - (count - 1) * frames_per_chunk
                min_tail_frames = min_tail_seconds * SAMPLE_RATE
                if 0 < tail_frames < min_tail_frames:
                    count -= 1
            if count > max_chunks:
                raise ValueError
            chunks = []
            offset_frames = 0
            for index in range(count):
                remaining = frames - offset_frames
                current_frames = (remaining if index == count - 1
                                  else min(frames_per_chunk, remaining))
                path = directory / f"chunk-{index:04d}.wav"
                with wave.open(str(path), "wb") as writer:
                    writer.setnchannels(1)
                    writer.setsampwidth(FRAME_BYTES)
                    writer.setframerate(SAMPLE_RATE)
                    writer.setcomptype("NONE", "not compressed")
                    reader.setpos(offset_frames)
                    left = current_frames
                    while left:
                        take = min(left, SAMPLE_RATE * 30)
                        data = reader.readframes(take)
                        if len(data) != take * FRAME_BYTES:
                            raise ValueError
                        writer.writeframesraw(data)
                        left -= take
                    writer.writeframes(b"")
                offset_ms = offset_frames * 1000 // SAMPLE_RATE
                duration_ms = (current_frames * 1000 + SAMPLE_RATE - 1) // SAMPLE_RATE
                chunks.append(AudioChunk(path, offset_ms, duration_ms))
                offset_frames += current_frames
            return tuple(chunks)
    except (OSError, EOFError, wave.Error, ValueError):
        raise ProviderError(ProviderErrorCode.INVALID_MEDIA) from None
