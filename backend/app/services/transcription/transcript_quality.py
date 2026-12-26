"""Shared transcript validation and deterministic text/subtitle export."""
import re
from app.core.domain import Segment, TranscriptOrigin, TranscriptResult

def normalized_text(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()

def validate_transcript(result: TranscriptResult) -> TranscriptResult:
    if not isinstance(result, TranscriptResult):
        raise ValueError("expected TranscriptResult")
    if not normalized_text(result.text):
        raise ValueError("transcript is empty")
    if result.duration_ms is not None and (type(result.duration_ms) is not int or result.duration_ms < 0):
        raise ValueError("invalid duration")
    if result.origin == TranscriptOrigin.MANUAL:
        if result.segments or result.duration_ms is not None:
            raise ValueError("manual transcript cannot claim media timestamps")
        return result
    if result.segments_valid:
        if not result.segments:
            raise ValueError("validated timeline cannot be empty")
        previous_start = -1
        for ordinal, segment in enumerate(result.segments):
            if not isinstance(segment, Segment) or segment.ordinal != ordinal:
                raise ValueError("invalid segment order")
            if segment.start_ms < previous_start or segment.end_ms <= segment.start_ms:
                raise ValueError("invalid or unordered segment interval")
            if result.duration_ms is not None and segment.end_ms > result.duration_ms:
                raise ValueError("segment exceeds media duration")
            if not segment.text.strip():
                raise ValueError("empty segment")
            if segment.speaker is not None and (len(segment.speaker) > 128 or any(ord(c) < 32 for c in segment.speaker)):
                raise ValueError("invalid speaker label")
            previous_start = segment.start_ms
    elif result.segments:
        raise ValueError("unvalidated segments must not be published")
    return result

def _timestamp(ms: int) -> str:
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"

def export_txt(result: TranscriptResult) -> str:
    validate_transcript(result)
    return normalized_text(result.text) + "\n"

def export_srt(result: TranscriptResult) -> str:
    validate_transcript(result)
    if not result.segments_valid:
        raise ValueError("SRT requires a validated timestamped timeline")
    blocks = []
    for segment in result.segments:
        text = f"{segment.speaker}: {segment.text}" if segment.speaker else segment.text
        blocks.append(f"{segment.ordinal + 1}\n{_timestamp(segment.start_ms)} --> {_timestamp(segment.end_ms)}\n{text}")
    return "\n\n".join(blocks) + "\n"

def _markdown_escape(value: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()#+.\-!|>])", r"\\\1", value)

def export_markdown(result: TranscriptResult, *, title: str = "Transcript") -> str:
    validate_transcript(result)
    lines = [f"# {_markdown_escape(title)}", ""]
    if result.language: lines.append(f"- Language: {_markdown_escape(result.language)}")
    lines.append(f"- Origin: {result.origin.value}")
    if result.model_version: lines.append(f"- Model: {_markdown_escape(result.model_version)}")
    if result.duration_ms is not None: lines.append(f"- Duration: {result.duration_ms} ms")
    lines.append("")
    if result.segments_valid:
        for segment in result.segments:
            label = f"{segment.start_ms} ms"
            if segment.speaker: label += f" · {_markdown_escape(segment.speaker)}"
            lines.extend([f"**[{label}]**", "", segment.text, ""])
    else:
        lines.extend([normalized_text(result.text), ""])
    return "\n".join(lines)