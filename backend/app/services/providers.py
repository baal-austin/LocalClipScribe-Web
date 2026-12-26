"""Async structural interfaces. Concrete adapters arrive in subsequent M2 tasks.

All implementations must enforce ownership, cancellation, deadlines, size limits
and network policy. External model requests additionally require live authorization
and budget admission in the calling service; these protocols do not grant access.
"""
from collections.abc import AsyncIterator
from typing import Protocol

from app.core.domain import (
    ASROptions,
    AssetRef,
    LLMOptions,
    LLMResult,
    Message,
    SourceMetadata,
    SourceRequest,
    SubtitleResult,
    TranscriptResult,
)
from app.core.execution import ExecutionContext


class SourceProvider(Protocol):
    async def probe(self, source: SourceRequest, ctx: ExecutionContext) -> SourceMetadata: ...

    async def subtitles(
        self, source: SourceRequest, metadata: SourceMetadata, ctx: ExecutionContext
    ) -> SubtitleResult: ...

    async def media(
        self, source: SourceRequest, metadata: SourceMetadata, ctx: ExecutionContext
    ) -> AssetRef: ...


class ASRProvider(Protocol):
    async def transcribe(
        self, asset: AssetRef, options: ASROptions, ctx: ExecutionContext
    ) -> TranscriptResult: ...


class LLMProvider(Protocol):
    async def generate(
        self, messages: tuple[Message, ...], options: LLMOptions, ctx: ExecutionContext
    ) -> LLMResult: ...


class StorageProvider(Protocol):
    async def put(
        self, asset: AssetRef, chunks: AsyncIterator[bytes], ctx: ExecutionContext
    ) -> None: ...

    def open(self, asset: AssetRef, ctx: ExecutionContext) -> AsyncIterator[bytes]: ...

    async def delete(self, asset: AssetRef, ctx: ExecutionContext) -> None: ...
