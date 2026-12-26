"""Bilibili public metadata and subtitle-only adapter; disabled by default."""
import json
from typing import Protocol
from urllib.parse import urlencode

from app.core.domain import (
    AssetRef, Platform, SourceMetadata, SourceRequest, SubtitleResult, SubtitleStatus,
)
from app.core.execution import ExecutionContext
from app.core.provider_errors import ProviderError, ProviderErrorCode
from app.services.sources.metadata import extract_identity
from app.services.sources.subtitle_parser import parse_subtitle


class Transport(Protocol):
    async def get(self, url: str, ctx: ExecutionContext) -> bytes: ...


class BilibiliProvider:
    def __init__(self, api: Transport, captions: Transport, *, language: str = "auto"):
        self.api = api
        self.captions = captions
        self.language = language

    async def _json(self, endpoint: str, params: dict, ctx: ExecutionContext) -> dict:
        data = await self.api.get(
            "https://api.bilibili.com/" + endpoint + "?" + urlencode(params), ctx
        )
        try:
            payload = json.loads(data)
            code = payload["code"]
            if type(code) is not int:
                raise ValueError
            if code in {-101, -403, -404, -412}:
                raise ProviderError(ProviderErrorCode.ACCESS_DENIED)
            if code != 0:
                raise ProviderError(ProviderErrorCode.TEMPORARY_FAILURE, retryable=True)
            if not isinstance(payload["data"], dict):
                raise ValueError
            return payload["data"]
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT) from None

    async def _view(self, source: SourceRequest, ctx: ExecutionContext):
        ctx.checkpoint()
        identity = extract_identity(source)
        if source.platform != Platform.BILIBILI or identity is None:
            raise ProviderError(ProviderErrorCode.SOURCE_UNSUPPORTED)
        bvid, part = identity
        data = await self._json("x/web-interface/view", {"bvid": bvid}, ctx)
        try:
            if data["bvid"] != bvid:
                raise ValueError
            page = next(p for p in data["pages"] if p["page"] == part)
            cid, seconds = page["cid"], page["duration"]
            if type(cid) is not int or cid <= 0 or type(seconds) is not int or seconds <= 0:
                raise ValueError
            if seconds > 7200:
                raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
            title = data["title"]
            if not isinstance(title, str) or not title.strip():
                raise ValueError
            return SourceMetadata(
                Platform.BILIBILI, bvid, title, part, seconds * 1000,
                content_version=str(cid),
            ), cid
        except (ValueError, TypeError, KeyError, StopIteration):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT) from None

    async def probe(self, source: SourceRequest, ctx: ExecutionContext) -> SourceMetadata:
        metadata, _ = await self._view(source, ctx)
        return metadata

    async def subtitles(
        self, source: SourceRequest, metadata: SourceMetadata, ctx: ExecutionContext
    ) -> SubtitleResult:
        try:
            current, cid = await self._view(source, ctx)
            if current != metadata:
                raise ProviderError(ProviderErrorCode.INVALID_RESULT)
            data = await self._json(
                "x/player/v2", {"bvid": current.canonical_id, "cid": cid}, ctx
            )
            # Unknown/missing schema or login restriction is not proof of absence.
            if data.get("need_login_subtitle") is True:
                return SubtitleResult(SubtitleStatus.FORBIDDEN)
            tracks = data["subtitle"]["subtitles"]
            if not isinstance(tracks, list):
                raise ValueError
            if not tracks:
                return SubtitleResult(SubtitleStatus.ABSENT)
            candidates = []
            for track in tracks:
                lang = track["lan"]
                url = track["subtitle_url"]
                if not isinstance(lang, str) or not isinstance(url, str) or not url:
                    raise ValueError
                normalized = lang.lower().removeprefix("ai-")
                if self.language != "auto" and normalized != self.language.lower():
                    continue
                candidates.append((lang, url))
            # No exact requested-language track: do not silently use a translation.
            if not candidates:
                return SubtitleResult(SubtitleStatus.ABSENT)
            # Auto cannot establish spoken language; favor manual tracks, then stable order.
            lang, url = sorted(candidates, key=lambda t: (t[0].startswith("ai-"), t[0]))[0]
            if url.startswith("//"):
                url = "https:" + url
            body = await self.captions.get(url, ctx)
            result = parse_subtitle(
                body.decode("utf-8-sig"), "json", language=lang,
                duration_ms=current.duration_ms,
            )
            return SubtitleResult(SubtitleStatus.AVAILABLE, result)
        except ProviderError as error:
            if error.code in {ProviderErrorCode.CANCELLED, ProviderErrorCode.DEADLINE_EXCEEDED}:
                raise
            if error.code == ProviderErrorCode.ACCESS_DENIED:
                return SubtitleResult(SubtitleStatus.FORBIDDEN)
            if error.retryable:
                return SubtitleResult(SubtitleStatus.TEMPORARY_ERROR)
            return SubtitleResult(SubtitleStatus.INVALID)
        except (ValueError, TypeError, KeyError, UnicodeError):
            return SubtitleResult(SubtitleStatus.INVALID)

    async def media(
        self, source: SourceRequest, metadata: SourceMetadata, ctx: ExecutionContext
    ) -> AssetRef:
        ctx.checkpoint()
        # No media acquisition until lawful access and private storage are implemented.
        raise ProviderError(ProviderErrorCode.ACCESS_DENIED)
