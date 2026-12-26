"""FunASR Paraformer adapter; model runtime is isolated in a configured Python env."""
import json
import logging
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core.domain import Segment, TranscriptOrigin, TranscriptResult
from app.core.provider_errors import ProviderError, ProviderErrorCode
from app.services.transcription.ffmpeg import convert_audio
from app.services.transcription.audio_chunks import split_pcm_wav
from app.services.transcription.chunk_payload import plan_digest, publish_chunk, load_chunk, file_digest
from app.services.transcription.subprocess_runner import run_process
from app.services.transcription.paraformer_session import ParaformerSession, PROTOCOL
from app.services.transcription.runtime_identity import canonical_digest

MAX_RESULT_BYTES = 8 * 1024 * 1024
MAX_SEGMENTS = 100_000


def timed_words(item, text, duration_ms):
    # Only use model-reported token boundaries. Never interpolate using file length.
    times = item.get("timestamp")
    if not isinstance(times, list) or not times or not text:
        return []
    last = times[-1]
    if (isinstance(last,(tuple,list)) and len(last)==2 and all(type(v) is int for v in last)
            and 0 <= last[0] < duration_ms < last[1] <= duration_ms+10):
        times = [*times[:-1], [last[0],duration_ms]]
    if any(not isinstance(t,(tuple,list)) or len(t)!=2 or
           any(type(v) is not int for v in t) or not 0<=t[0]<t[1]<=duration_ms
           for t in times) or any(a[0]>b[0] for a,b in zip(times,times[1:])):
        return []
    tokens = list(re.finditer(r"[A-Za-z]+|[^\W_]",text))
    if len(tokens)!=len(times):
        return [{"text":text,"start":times[0][0],"end":max(t[1] for t in times)}]
    cues=[]
    start=offset=0
    for i,t in enumerate(times):
        end = tokens[i+1].start() if i+1<len(times) else len(text)
        if i+1==len(times) or re.search("[。！？!?，；]",text[tokens[i].end():end]) or i-start>=23:
            cues.append({"text":text[offset:end],"start":times[start][0],"end":t[1]})
            start,offset=i+1,end
    return cues


def parse_funasr_result(payload: object, *, duration_ms: int, model_version: str) -> TranscriptResult:
    try:
        if not isinstance(payload, list) or not payload:
            raise ValueError
        texts, segments = [], []
        complete_timeline = True
        for item in payload:
            if not isinstance(item, dict):
                raise ValueError
            text = item.get("text")
            if text is not None:
                if not isinstance(text, str):
                    raise ValueError
                if text.strip():
                    texts.append(text.strip())
            sentence_info = item.get("sentence_info")
            if text and isinstance(sentence_info or [],list) and all(isinstance(x,dict) for x in sentence_info or []):
                joined = "".join(str(x.get("text",x.get("sentence",""))) for x in sentence_info or [])
                # FunASR may put punctuation in a separate field. Use original
                # slices only when all spoken characters match in order.
                if sentence_info and "".join(text.split()) != "".join(joined.split()):
                    chars = list(re.finditer(r"\w", text))
                    clean = lambda value: re.sub(r"\W", "", value)
                    parts = [clean(str(x.get("text", x.get("sentence", "")))) for x in sentence_info]
                    if all(parts) and "".join(parts) == clean(text):
                        aligned = []
                        cursor = pos = 0
                        for row, part in zip(sentence_info, parts):
                            cursor += len(part)
                            stop = chars[cursor].start() if cursor < len(chars) else len(text)
                            aligned.append(dict(row, text=text[pos:stop]))
                            pos = stop
                        sentence_info, joined = aligned, text
                # Last frame can extend one 10 ms tick into decoder padding.
                if sentence_info:
                    last = sentence_info[-1]
                    start, end = last.get("start"), last.get("end")
                    if (type(start) is int and type(end) is int
                            and 0 <= start < duration_ms < end <= duration_ms + 10):
                        sentence_info = [*sentence_info[:-1], dict(last, end=duration_ms)]
                previous = segments[-1].start_ms if segments else 0
                for idx, row in enumerate(sentence_info or []):
                    start, end = row.get("start"), row.get("end")
                    part = row.get("text", row.get("sentence"))
                    if (type(start) is not int or type(end) is not int
                            or not previous <= start < end <= duration_ms
                            or not isinstance(part, str) or not part.strip()):
                        logging.getLogger(__name__).warning(
                            "Paraformer invalid cue index=%d start=%s end=%s duration_ms=%d",
                            idx,start if type(start) is int else None,
                            end if type(end) is int else None,duration_ms)
                        sentence_info = None
                        break
                    previous = start
                if not sentence_info or "".join(text.split()) != "".join(joined.split()):
                    sentence_info = timed_words(item,text,duration_ms) or sentence_info
            if sentence_info is None or sentence_info == []:
                if text and text.strip():
                    complete_timeline = False
                continue
            if not isinstance(sentence_info, list):
                raise ValueError
            item_segments = []
            for sentence in sentence_info:
                if not isinstance(sentence, dict):
                    raise ValueError
                content = sentence.get("text", sentence.get("sentence"))
                start, end = sentence.get("start"), sentence.get("end")
                if not isinstance(content, str) or not content.strip():
                    raise ValueError
                if type(start) is not int or type(end) is not int or start < 0 or end <= start:
                    raise ValueError
                if end > duration_ms:
                    raise ValueError
                segments.append(Segment(len(segments), start, end, content.strip()))
                item_segments.append(content.strip())
                if len(segments) > MAX_SEGMENTS:
                    raise ValueError
            joined = "\n".join(item_segments)
            if text and text.strip():
                if "".join(text.split()) != "".join(joined.split()):
                    complete_timeline = False
            elif joined:
                texts.append(joined)
        # Preserve all recognized text; never publish a partial timeline as complete.
        if segments and complete_timeline:
            transcript = "\n".join(s.text for s in segments)
        else:
            transcript = "\n".join(texts)
            segments = []
        if not transcript.strip():
            raise ValueError
        return TranscriptResult(
            text=transcript, origin=TranscriptOrigin.ASR, language="zh",
            duration_ms=duration_ms, model_version=model_version,
            segments=tuple(segments), segments_valid=bool(segments),
        )
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ProviderError(ProviderErrorCode.INVALID_RESULT) from None


class ParaformerProvider:
    def __init__(self, storage, *, python: str = sys.executable, runner_script: Path,
                 model_version: str = "paraformer-zh", ffmpeg: str = "ffmpeg",
                 max_bytes: int = 500 * 1024 * 1024, max_seconds: int = 7200,
                 chunk_seconds: int = 300, model_fingerprint: str | None = None, runner=run_process, runtime_identity=None, task_session=False,
                 session_factory=None, session_protocol=None, session_client_file=None):
        if not model_version or max_bytes <= 0 or max_seconds <= 0:
            raise ValueError("invalid Paraformer configuration")
        self.storage, self.python = storage, python
        self.runner_script = runner_script.resolve()
        self.model_version, self.ffmpeg = model_version, ffmpeg
        self.max_bytes, self.max_seconds, self.runner = max_bytes, max_seconds, runner
        if type(chunk_seconds) is not int or not 30 <= chunk_seconds <= 900:
            raise ValueError('invalid chunk duration')
        self.chunk_seconds = chunk_seconds
        if model_fingerprint is not None and (not isinstance(model_fingerprint, str) or len(model_fingerprint) != 64 or any(c not in "0123456789abcdef" for c in model_fingerprint)):
            raise ValueError("model fingerprint must be a SHA-256 manifest digest")
        self.model_fingerprint = model_fingerprint
        self.runtime_identity = runtime_identity
        self.fallback = None
        self.task_session = task_session
        self.session_factory = session_factory
        self.session_protocol = session_protocol
        self.session_client_file = Path(session_client_file) if session_client_file else Path(__file__).with_name('paraformer_session.py')

    async def transcribe(self, asset, options, ctx):
        ctx.require_asset(asset)
        if options.model not in {"auto", "paraformer", self.model_version}:
            raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
        if options.language not in {"auto", "zh", "zh-cn"}:
            raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
        if not self.runner_script.is_file():
            raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
        terms = []
        for term in options.terms:
            if not isinstance(term, str) or not term.strip() or len(term) > 80 or "\n" in term or "\x00" in term:
                raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
            terms.append(term.strip())
        if len(terms) > 100:
            raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
        with TemporaryDirectory(prefix="lcs-paraformer-") as directory:
            root = Path(directory)
            source, wav, output, hotwords = root / "input.media", root / "audio.wav", root / "result.json", root / "hotwords.txt"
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
            if terms:
                hotwords.write_text("\n".join(terms), encoding="utf-8")
            # D2-A can return an empty transcript for an isolated credit/music tail.
            # Retain every frame and recognize it with the preceding context.
            tail = 30 if self.task_session and self.chunk_seconds == 300 else 10
            chunks = split_pcm_wav(wav, root, chunk_seconds=self.chunk_seconds,
                                   min_tail_seconds=tail)
            texts, all_segments = [], []
            fingerprint = self.runtime_identity(ctx) if self.runtime_identity else self.model_fingerprint
            if self.task_session and fingerprint:
                fingerprint=canonical_digest(dict(base=fingerprint,protocol=self.session_protocol or PROTOCOL,result_schema='funasr-v1',cache_policy='fresh-per-request',runner=file_digest(self.runner_script,ctx),client=file_digest(self.session_client_file,ctx),provider=file_digest(Path(__file__),ctx)))
            plan = (plan_digest(source, 'paraformer', self.model_version, options,
                                self.chunk_seconds, ctx, fingerprint)
                    if fingerprint and (ctx.on_chunk is not None or ctx.load_chunk is not None) else None)
            all_timed = True
            transcript_chars = 0
            def new_session():
                child = (self.session_factory or ParaformerSession)(
                    self.python, self.runner_script, root, ctx)
                child.plan = plan
                return child

            session = new_session() if self.task_session else None
            backup = self.fallback if session and ctx.gpu_guard is not None else None
            if backup:
                from app.release.compute import current
                if not current().permits("whisper", "gpu"):
                    backup = None
            rescue_plan = canonical_digest(dict(primary=plan, backup=backup.model_version)) if backup and plan else None
            mixed = False

            async def recognize(chunk, index):
                nonlocal session
                for attempt in range(2):
                    ctx.checkpoint()
                    try:
                        payload = await session.infer(chunk, index, hotwords if terms else None)
                        return parse_funasr_result(payload, duration_ms=chunk.duration_ms,
                                                   model_version=self.model_version)
                    except ProviderError as exc:
                        if not backup or exc.code not in (ProviderErrorCode.INVALID_RESULT, ProviderErrorCode.NO_SPEECH):
                            raise
                    await session.close()
                    ctx.checkpoint()
                    logging.getLogger(__name__).warning("ASR recovery start_ms=%d end_ms=%d engine=%s",
                        chunk.offset_ms, chunk.offset_ms + chunk.duration_ms,
                        "whisper" if attempt else "paraformer")
                    session = new_session()  # lazy startup, previous child fully closed
                return await backup.rescue(chunk, options, ctx)

            try:
                for index, chunk in enumerate(chunks):
                    ctx.progress("recognizing", int(index * 100 / len(chunks)))
                    result = (load_chunk(ctx, plan, index, chunk, self.model_version)
                              if fingerprint else None)
                    if result is None and rescue_plan:
                        result = load_chunk(ctx, rescue_plan, index, chunk, backup.model_version)
                    if result is None:
                        if session is not None:
                            result = await recognize(chunk, index)
                        else:
                            output = root / f"result-{index:04d}.json"
                            command = [self.python, "-u", str(self.runner_script), str(chunk.path), str(output)]
                            if terms:
                                command.extend(["--hotwords", str(hotwords)])
                            await self.runner(command, ctx)
                            ctx.checkpoint()
                            try:
                                if output.stat().st_size > MAX_RESULT_BYTES:
                                    raise ProviderError(ProviderErrorCode.INVALID_RESULT)
                                payload = json.loads(output.read_text(encoding="utf-8"))
                            except (OSError, UnicodeError, json.JSONDecodeError):
                                raise ProviderError(ProviderErrorCode.INVALID_RESULT) from None
                            result = parse_funasr_result(payload, duration_ms=chunk.duration_ms,
                                                         model_version=self.model_version)
                    transcript_chars += len(result.text)
                    if transcript_chars > MAX_RESULT_BYTES:
                        raise ProviderError(ProviderErrorCode.INVALID_RESULT)
                    rescued = backup and result.model_version == backup.model_version
                    if rescued:
                        mixed = True
                    publish_chunk(ctx, rescue_plan if rescued else plan, index, chunk, result)
                    texts.append(result.text)
                    if not result.segments_valid:
                        all_timed = False
                    for segment in result.segments:
                        if len(all_segments) >= MAX_SEGMENTS:
                            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
                        all_segments.append(Segment(len(all_segments),
                            segment.start_ms + chunk.offset_ms, segment.end_ms + chunk.offset_ms,
                            segment.text, segment.speaker))
            finally:
                if session is not None:
                    await session.close(force=sys.exc_info()[0] is not None)
            if not texts:
                raise ProviderError(ProviderErrorCode.NO_SPEECH)
            transcript = "\n".join(texts)
            if all_timed and all_segments:
                transcript = "\n".join(segment.text for segment in all_segments)
                from app.services.transcription.speakers import label
                all_segments = label(wav, all_segments, ctx)
            return TranscriptResult(text=transcript, origin=TranscriptOrigin.ASR,
                language="zh", duration_ms=duration, model_version=(self.model_version + "+" + backup.model_version if mixed else self.model_version),
                segments=tuple(all_segments) if all_timed and all_segments else (),
                segments_valid=bool(all_timed and all_segments))
