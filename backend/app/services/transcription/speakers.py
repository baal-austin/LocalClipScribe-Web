"""Local, per-recording speaker clustering. Embeddings never leave memory."""
import hashlib
import logging
import wave
from dataclasses import replace
from pathlib import Path

MODEL = Path(__file__).resolve().parents[4] / "models/speaker.onnx"
DIGEST = "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b"


def label(wav, cues, ctx):
    if not MODEL.is_file() or not cues:
        return cues
    try:
        import numpy as np
        import sherpa_onnx as so
        with MODEL.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != DIGEST:
                raise ValueError("speaker model checksum")
        encoder = so.SpeakerEmbeddingExtractor(so.SpeakerEmbeddingExtractorConfig(
            model=str(MODEL), num_threads=2, provider="cpu"))
    except (ImportError, OSError, ValueError, RuntimeError):
        logging.exception("Speaker model unavailable")
        return cues

    vectors = []
    with wave.open(str(wav), "rb") as audio:
        if audio.getparams()[:3] != (1, 2, 16000):
            return cues
        for i, cue in enumerate(cues):
            if i % 10 == 0:
                ctx.checkpoint()
            # Exclude shared audio at overlapping subtitle boundaries.
            start = max(cue.start_ms, cues[i-1].end_ms if i else 0)
            end = min(cue.end_ms, cues[i+1].start_ms if i+1 < len(cues) else cue.end_ms)
            width = min(8000, end - start)
            if width < 900 or start * 16 >= audio.getnframes():
                continue
            audio.setpos(start * 16)
            samples = np.frombuffer(audio.readframes(width * 16), dtype="<i2").astype("float32") / 32768
            if len(samples) < 14400 or np.max(np.abs(samples)) < 0.005:
                continue
            try:
                stream = encoder.create_stream()
                stream.accept_waveform(16000, samples)
                stream.input_finished()
                if encoder.is_ready(stream):
                    vector = np.asarray(encoder.compute(stream))
                    norm = np.linalg.norm(vector)
                    if norm > 0 and np.isfinite(norm):
                        vectors.append((i, width, vector / norm))
            except (RuntimeError, ValueError, OSError):
                logging.warning("Speaker analysis failed at cue %d", i)
                continue
    ctx.checkpoint()
    return assign(cues, vectors)


def assign(cues, vectors):
    import numpy as np
    # Establish centroids from longer utterances before matching short replies.
    centers = []
    for _, width, v in sorted(vectors, key=lambda row: -row[1]):
        if width < 1500:
            break
        scores = [v @ c for c in centers]
        if not scores or max(scores) < .36:
            if len(centers) < 16:
                centers.append(v)
        elif max(scores) >= .55:
            k = int(np.argmax(scores))
            mean = centers[k] + v
            centers[k] = mean / np.linalg.norm(mean)
    result = list(cues)
    names = {}
    for i, width, v in vectors:
        if not centers:
            break
        scores = [v @ c for c in centers]
        best = max(scores)
        if best < (.52 if width < 1500 else .42):
            continue
        if len(scores) > 1 and best - sorted(scores)[-2] < .08:
            continue
        k = scores.index(best)
        number = names.setdefault(k, len(names) + 1)
        result[i] = replace(cues[i], speaker=f"说话人{number}")
    return result
