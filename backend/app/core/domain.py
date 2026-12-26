"""Provider boundary types; independent of HTTP, ORM and model runtimes."""
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class Platform(StrEnum):
    BILIBILI = "bilibili"
    DOUYIN = "douyin"
    XIAOHONGSHU = "xiaohongshu"
    YOUTUBE = "youtube"
    WECHAT = "wechat"


class TranscriptOrigin(StrEnum):
    SUBTITLE = "subtitle"
    ASR = "asr"
    MANUAL = "manual"


class SubtitleStatus(StrEnum):
    AVAILABLE = "available"
    ABSENT = "absent"
    TEMPORARY_ERROR = "temporary_error"
    FORBIDDEN = "forbidden"
    INVALID = "invalid"


def _nonnegative_int(value: int, field: str) -> None:
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a nonnegative integer")


@dataclass(frozen=True, slots=True)
class AssetRef:
    """Opaque tenant-owned asset identity, never a filesystem path or URL."""

    user_id: UUID
    asset_id: UUID


@dataclass(frozen=True, slots=True)
class Segment:
    ordinal: int
    start_ms: int
    end_ms: int
    text: str
    speaker: str | None = None

    def __post_init__(self) -> None:
        for name in ("ordinal", "start_ms", "end_ms"):
            _nonnegative_int(getattr(self, name), name)
        if self.end_ms < self.start_ms:
            raise ValueError("segment end precedes start")
        if not self.text.strip():
            raise ValueError("empty segment")


@dataclass(frozen=True, slots=True)
class TranscriptResult:
    text: str
    origin: TranscriptOrigin
    language: str | None = None
    duration_ms: int | None = None
    model_version: str | None = None
    segments: tuple[Segment, ...] = ()
    segments_valid: bool = False

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("empty transcript")
        if self.duration_ms is not None:
            _nonnegative_int(self.duration_ms, "duration_ms")
        if self.origin == TranscriptOrigin.MANUAL and (
            self.duration_ms is not None or self.segments or self.segments_valid
        ):
            raise ValueError("manual input has no media timeline")
        if self.segments_valid != bool(self.segments):
            raise ValueError("only complete validated timelines may be supplied")
        previous_start = -1
        for index, segment in enumerate(self.segments):
            if segment.ordinal != index or segment.start_ms < previous_start:
                raise ValueError("segments must be ordered with contiguous ordinals")
            if self.duration_ms is not None and segment.end_ms > self.duration_ms:
                raise ValueError("segment exceeds known media duration")
            previous_start = segment.start_ms


@dataclass(frozen=True, slots=True)
class SourceRequest:
    platform: Platform
    url: str
    # Untrusted input: provider must enforce approved origin and egress policy.


@dataclass(frozen=True, slots=True)
class SourceMetadata:
    platform: Platform
    canonical_id: str
    title: str
    part: int | None = None
    duration_ms: int | None = None
    language: str | None = None
    content_version: str | None = None

    def __post_init__(self) -> None:
        if not self.canonical_id.strip() or not self.title.strip():
            raise ValueError("source identity and title are required")
        if self.part is not None and (type(self.part) is not int or self.part < 1):
            raise ValueError("part must be a positive integer")
        if self.duration_ms is not None:
            _nonnegative_int(self.duration_ms, "duration_ms")


@dataclass(frozen=True, slots=True)
class SubtitleResult:
    status: SubtitleStatus
    transcript: TranscriptResult | None = None

    def __post_init__(self) -> None:
        if (self.status == SubtitleStatus.AVAILABLE) != (self.transcript is not None):
            raise ValueError("available subtitle requires a transcript, otherwise none")
        if self.transcript and self.transcript.origin != TranscriptOrigin.SUBTITLE:
            raise ValueError("subtitle must have subtitle origin")


@dataclass(frozen=True, slots=True)
class ASROptions:
    model: str = "auto"
    language: str = "auto"
    terms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Message:
    role: str
    content: str

    def __post_init__(self) -> None:
        if self.role not in {"system", "user", "assistant"}:
            raise ValueError("unsupported message role")


@dataclass(frozen=True, slots=True)
class LLMOptions:
    model: str
    max_output_tokens: int
    temperature: float = 0.0

    def __post_init__(self) -> None:
        if type(self.max_output_tokens) is not int or self.max_output_tokens <= 0:
            raise ValueError("positive integer output budget required")
        if not 0 <= self.temperature <= 2:
            raise ValueError("temperature out of range")


@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None

    def __post_init__(self) -> None:
        for name in ("input_tokens", "output_tokens", "reasoning_tokens"):
            value = getattr(self, name)
            if value is not None:
                _nonnegative_int(value, name)


@dataclass(frozen=True, slots=True)
class LLMResult:
    content: str
    finish_reason: str
    model_version: str
    usage: TokenUsage = TokenUsage()
    provider_request_id: str | None = None
    # A result is not necessarily publishable: caller must validate termination,
    # structure, coverage, and evidence before committing a document.
