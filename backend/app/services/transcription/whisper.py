"""whisper.cpp CLI adapter for explicitly configured local models."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core.domain import TranscriptOrigin
from app.core.provider_errors import ProviderError, ProviderErrorCode
from app.services.sources.subtitle_parser import parse_subtitle
from app.services.transcription.ffmpeg import convert_audio
from app.services.transcription.audio_chunks import split_pcm_wav
from app.services.transcription.chunk_payload import plan_digest, publish_chunk, load_chunk, file_digest
from app.core.domain import Segment, TranscriptResult
from app.services.transcription.subprocess_runner import run_process
from app.services.transcription.whisper_batch import run_batch, PROTOCOL
from app.services.transcription.runtime_identity import canonical_digest


MAX_TRANSCRIPT_CHARS = 8 * 1024 * 1024
MAX_TOTAL_SEGMENTS = 100_000


class WhisperProvider:
    def __init__(self, storage, *, executable: str, model_path: Path, model_version: str,
                 ffmpeg: str = "ffmpeg", max_bytes: int = 500 * 1024 * 1024,
                 max_seconds: int = 7200, chunk_seconds: int = 300, runner=run_process, runtime_identity=None, batch=False):
        if (not model_version or max_bytes <= 0 or max_seconds <= 0
                or type(chunk_seconds) is not int or not 30 <= chunk_seconds <= 900):
            raise ValueError("invalid whisper configuration")
        self.storage = storage
        self.executable = executable
        self.model_path = model_path.resolve()
        self.model_version = model_version
        self.ffmpeg = ffmpeg
        self.max_bytes = max_bytes
        self.max_seconds = max_seconds
        self.chunk_seconds = chunk_seconds
        self.runner = runner
        self.runtime_identity = runtime_identity
        self.batch = batch

    def _read_result(self, prefix, chunk, options):
        try:
            srt, txt = prefix.with_suffix('.srt'), prefix.with_suffix('.txt')
            if max(srt.stat().st_size, txt.stat().st_size) > 8 * 1024 * 1024:
                raise ProviderError(ProviderErrorCode.INVALID_RESULT)
            raw, plain = srt.read_text(encoding='utf-8-sig'), txt.read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT) from None
        if not raw.strip() and not plain.strip():
            raise ProviderError(ProviderErrorCode.NO_SPEECH)
        result = parse_subtitle(raw, 'srt', duration_ms=chunk.duration_ms)
        if ''.join(result.text.split()) != ''.join(plain.split()):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        return replace(result, origin=TranscriptOrigin.ASR,
            language=None if options.language == 'auto' else options.language,
            model_version=self.model_version)

    async def rescue(self, chunk, options, ctx):
        ctx.checkpoint()
        if not self.batch or ctx.gpu_guard is None or not self.model_path.is_file():
            raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
        if self.runtime_identity:
            self.runtime_identity(ctx)
        prefix = chunk.path.with_name("rescue-" + chunk.path.stem)
        command = [self.executable, "-m", str(self.model_path), "-l", "zh",
                   "-osrt", "-otxt", "-f", str(chunk.path), "-of", str(prefix)]
        done = []
        await run_batch(command, [chunk.path], ctx, done.append)
        ctx.checkpoint()
        if done != [0]:
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        return self._read_result(prefix, chunk, replace(options, language="zh"))

    async def transcribe(self, asset, options, ctx):
        ctx.require_asset(asset)
        if options.model not in {"auto", "whisper", self.model_version}:
            raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
        if not self.model_path.is_file():
            raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
        # Language is data, not a CLI option; only known-shaped identifiers allowed.
        if not options.language.isascii() or not options.language.isalpha():
            raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
        hint = ", ".join(options.terms)
        if len(hint) > 500 or "\x00" in hint:
            raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
        with TemporaryDirectory(prefix="lcs-whisper-") as directory:
            root = Path(directory)
            source, wav, prefix = root / "input.media", root / "audio.wav", root / "result"
            total = 0
            with source.open("wb") as handle:
                async for chunk in self.storage.open(asset, ctx):
                    ctx.checkpoint()
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
                    handle.write(chunk)
            if total == 0:
                raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
            duration = await convert_audio(source, wav, self.ffmpeg, ctx,
                                           max_seconds=self.max_seconds, runner=self.runner)
            chunks = split_pcm_wav(wav, root, chunk_seconds=self.chunk_seconds)
            all_segments, texts = [], []
            fingerprint = self.runtime_identity(ctx) if self.runtime_identity else file_digest(self.model_path, ctx)
            if self.batch:
                fingerprint = canonical_digest(dict(base=fingerprint, protocol=PROTOCOL,
                    client=file_digest(Path(__file__).with_name('whisper_batch.py'),ctx),
                    provider=file_digest(Path(__file__),ctx)))
            plan = (plan_digest(source, 'whisper', self.model_version, options,
                                self.chunk_seconds, ctx, fingerprint)
                    if ctx.on_chunk is not None or ctx.load_chunk is not None else None)
            def read_result(prefix, chunk):
                return self._read_result(prefix, chunk, options)
            cached = {}
            if self.batch:
                pending = []
                command = [self.executable, '-m', str(self.model_path), '-l', options.language, '-osrt', '-otxt']
                if hint:
                    command.extend(['--prompt', hint, '--carry-initial-prompt'])
                for index, chunk in enumerate(chunks):
                    result = load_chunk(ctx, plan, index, chunk, self.model_version)
                    if result is not None:
                        cached[index] = result
                    else:
                        pending.append(index)
                        command.extend(['-f', str(chunk.path), '-of', str(root / f'result-{index:04d}')])
                def completed(position):
                    index = pending[position]
                    ctx.progress('recognizing', int(index * 100 / len(chunks)))
                    result = read_result(root / f'result-{index:04d}', chunks[index])
                    publish_chunk(ctx, plan, index, chunks[index], result)
                    cached[index] = result
                if pending:
                    await run_batch(command, [chunks[i].path for i in pending], ctx, completed)
            all_timed = True
            transcript_chars = 0
            for index, chunk in enumerate(chunks):
                ctx.progress("recognizing", int(index * 100 / len(chunks)))
                result = cached[index] if self.batch else load_chunk(ctx, plan, index, chunk, self.model_version)
                if result is None:
                    prefix = root / f"result-{index:04d}"
                    command = [self.executable, "-m", str(self.model_path), "-f", str(chunk.path),
                               "-l", options.language, "-osrt", "-otxt", "-of", str(prefix)]
                    if hint:
                        command.extend(["--prompt", hint, "--carry-initial-prompt"])
                    if self.model_version == "whisper-large-v3-turbo-cpu":
                        command.append("--print-progress")
                        original_progress = ctx.on_progress

                        def chunk_progress(phase, percent, index=index, original_progress=original_progress):
                            if phase == "whisper_chunk" and percent is not None:
                                overall = (index * 100 + percent) // len(chunks)
                                original_progress("recognizing", min(99, overall))
                            else:
                                original_progress(phase, percent)

                        chunk_ctx = replace(ctx, on_progress=chunk_progress)
                        await self.runner(command, chunk_ctx)
                    else:
                        await self.runner(command, ctx)
                    ctx.checkpoint()
                    try:
                        srt, txt = prefix.with_suffix(".srt"), prefix.with_suffix(".txt")
                        if max(srt.stat().st_size, txt.stat().st_size) > 8 * 1024 * 1024:
                            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
                        raw = srt.read_text(encoding="utf-8-sig")
                        plain = txt.read_text(encoding="utf-8-sig")
                    except (OSError, UnicodeError):
                        raise ProviderError(ProviderErrorCode.INVALID_RESULT) from None
                    if not raw.strip() and not plain.strip():
                        raise ProviderError(ProviderErrorCode.NO_SPEECH)
                    if self.model_version == "whisper-large-v3-turbo-cpu":
                        result = parse_cpu_srt(raw, chunk.duration_ms)
                    else:
                        result = parse_subtitle(raw, "srt", duration_ms=chunk.duration_ms)
                    if "".join(result.text.split()) != "".join(plain.split()):
                        raise ProviderError(ProviderErrorCode.INVALID_RESULT)
                else:
                    plain = result.text
                transcript_chars += len(plain)
                if transcript_chars > MAX_TRANSCRIPT_CHARS:
                    raise ProviderError(ProviderErrorCode.INVALID_RESULT)
                if not self.batch:
                    publish_chunk(ctx, plan, index, chunk, replace(result,
                        origin=TranscriptOrigin.ASR,
                        language=None if options.language == 'auto' else options.language,
                        model_version=self.model_version))
                texts.append(plain.strip())
                if not result.segments:
                    all_timed = False
                for segment in result.segments:
                    if len(all_segments) >= MAX_TOTAL_SEGMENTS:
                        raise ProviderError(ProviderErrorCode.INVALID_RESULT)
                    all_segments.append(Segment(len(all_segments),
                        segment.start_ms + chunk.offset_ms, segment.end_ms + chunk.offset_ms,
                        segment.text, segment.speaker))
            if not any(texts):
                raise ProviderError(ProviderErrorCode.NO_SPEECH)
            transcript = "\n".join(texts)
            if all_timed and all_segments:
                transcript = "\n".join(segment.text for segment in all_segments)
                from app.services.transcription.speakers import label
                all_segments = label(wav, all_segments, ctx)
            return TranscriptResult(text=transcript, origin=TranscriptOrigin.ASR,
                language=None if options.language == "auto" else options.language,
                duration_ms=duration, model_version=self.model_version,
                segments=tuple(all_segments) if all_timed and all_segments else (),
                segments_valid=bool(all_timed and all_segments))


def parse_cpu_srt(raw, duration_ms):
    # Whisper uses a 10 ms time base and may end in the decoder's padding.
    result = parse_subtitle(raw, "srt")
    # Whisper can emit a zero-width fragment at a cue boundary. Join adjacent
    # text under the real outer time bounds; never create a synthetic interval.
    merged = []
    pending = []
    for cue in result.segments:
        if cue.start_ms == cue.end_ms:
            pending.append(cue)
            continue
        if pending:
            cue = replace(cue, start_ms=pending[0].start_ms,
                          text=" ".join(c.text for c in pending+[cue]))
            pending.clear()
        merged.append(replace(cue, ordinal=len(merged)))
    if pending and merged and pending[-1].end_ms <= duration_ms:
        last = merged[-1]
        merged[-1] = replace(last, end_ms=max(last.end_ms,pending[-1].end_ms),
                             text=" ".join(c.text for c in [last]+pending))
        pending.clear()
    if pending:
        return replace(result,duration_ms=duration_ms,segments=(),segments_valid=False)
    clipped = tuple(replace(cue, end_ms=min(cue.end_ms, duration_ms))
                    for cue in merged if cue.start_ms < duration_ms)
    if len(clipped) != len(merged) or any(s.end_ms <= s.start_ms for s in clipped):
        return replace(result, duration_ms=duration_ms, segments=(), segments_valid=False)
    return replace(result, duration_ms=duration_ms, segments=clipped)
