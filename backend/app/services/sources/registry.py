"""Fail-closed registry: no concrete network provider is enabled by default."""
from collections.abc import Mapping
from dataclasses import dataclass

from app.core.domain import Platform, SourceRequest
from app.core.provider_errors import ProviderError, ProviderErrorCode
from app.services.providers import SourceProvider
from app.services.sources.url_policy import classify_url


@dataclass(frozen=True, slots=True)
class Registration:
    provider: SourceProvider
    enabled: bool = False
    review_ref: str | None = None


class SourceRegistry:
    def __init__(self, entries: Mapping[Platform, Registration] | None = None):
        self._entries = dict(entries or {})

    def resolve(self, url: str) -> tuple[SourceRequest, SourceProvider]:
        request = classify_url(url)
        entry = self._entries.get(request.platform)
        if not entry or not entry.enabled or not (entry.review_ref or "").strip():
            raise ProviderError(ProviderErrorCode.SOURCE_DISABLED)
        return request, entry.provider
