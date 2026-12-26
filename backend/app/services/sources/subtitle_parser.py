"""Strict offline subtitle parsing. No fetches, no guessed timestamps."""
import html
import json
import re
from decimal import Decimal, InvalidOperation

from app.core.domain import Segment, TranscriptOrigin, TranscriptResult
from app.core.provider_errors import ProviderError, ProviderErrorCode

MAX_SUBTITLE_BYTES = 8 * 1024 * 1024
MAX_CUES = 100_000
_TIMESTAMP = re.compile(r"(?:(\d{2,}):)?([0-5]\d):([0-5]\d)[,.](\d{3})")
_TIMING = re.compile(r"^(\S+)\s+-->\s+(\S+)(?:\s+.*)?$")


def _ms(value: str) -> int:
    m = _TIMESTAMP.fullmatch(value)
    if not m:
        raise ValueError("invalid timestamp")
    h, minute, second, milli = m.groups()
    return ((int(h or 0) * 60 + int(minute)) * 60 + int(second)) * 1000 + int(milli)


def _seconds_ms(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ValueError("invalid numeric time")
    result = Decimal(value) * 1000
    if not result.is_finite() or result < 0 or result != result.to_integral_value():
        raise ValueError("time is not a nonnegative integer millisecond")
    return int(result)


def _clean(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("invalid text")
    return html.unescape(re.sub(r"<[^>]*>", "", value)).strip()


def _integer(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("invalid integer millisecond")
    return value


def _timed_text(data: str, extension: str):
    blocks = re.split(r"\n[ \t]*\n", data.replace("\r\n", "\n").replace("\r", "\n").strip())
    if extension == "vtt":
        if not blocks or not re.fullmatch(r"WEBVTT(?:[ \t].*)?", blocks[0].split("\n")[0]):
            raise ValueError("missing WEBVTT header")
        # Header metadata is not a cue; missing blank line is invalid.
        if "-->" in blocks[0]:
            raise ValueError("invalid WEBVTT header")
        blocks = blocks[1:]
    for block in blocks:
        lines = block.splitlines()
        if extension == "vtt" and (
            lines[0] in ("NOTE", "STYLE", "REGION") or lines[0].startswith("NOTE ")
        ):
            continue
        index = 0 if "-->" in lines[0] else 1
        if index >= len(lines) or (extension == "srt" and index == 1 and not lines[0].isdigit()):
            raise ValueError("invalid cue")
        match = _TIMING.fullmatch(lines[index].strip())
        if not match:
            raise ValueError("missing cue timing")
        start, end = map(_ms, match.groups())
        yield _clean("\n".join(lines[index + 1:])), start, end


def _json_cues(data: str, extension: str):
    payload = json.loads(data, parse_float=Decimal)
    if not isinstance(payload, dict):
        raise ValueError("invalid subtitle payload")
    key = "body" if extension == "json" else "events"
    entries = payload[key]
    if not isinstance(entries, list):
        raise ValueError("invalid cue list")
    for entry in entries:
        if extension == "json":
            yield _clean(entry["content"]), _seconds_ms(entry["from"]), _seconds_ms(entry["to"])
        else:
            # JSON3 may include control/window events without text.
            if "segs" not in entry:
                continue
            if not isinstance(entry["segs"], list):
                raise ValueError("invalid segments")
            text = _clean("".join(seg["utf8"] for seg in entry["segs"]))
            if not text:
                continue
            start = _integer(entry["tStartMs"])
            yield text, start, start + _integer(entry["dDurationMs"])


def parse_subtitle(
    data: str, extension: str, *, language: str | None = None,
    duration_ms: int | None = None,
) -> TranscriptResult:
    try:
        if len(data) > MAX_SUBTITLE_BYTES or len(data.encode("utf-8")) > MAX_SUBTITLE_BYTES:
            raise ValueError("subtitle too large")
        data = data.removeprefix("\ufeff")
        if extension in {"srt", "vtt"}:
            cues = _timed_text(data, extension)
        elif extension in {"json", "json3"}:
            cues = _json_cues(data, extension)
        else:
            raise ValueError("unsupported subtitle format")
        segments = []
        for index, (text, start, end) in enumerate(cues):
            if index >= MAX_CUES:
                raise ValueError("too many cues")
            if not text:
                continue
            segments.append(Segment(len(segments), start, end, text))
        return TranscriptResult(
            "\n".join(s.text for s in segments), TranscriptOrigin.SUBTITLE,
            language=language, duration_ms=duration_ms, segments=tuple(segments),
            segments_valid=True,
        )
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, InvalidOperation, OverflowError):
        raise ProviderError(ProviderErrorCode.INVALID_RESULT) from None
