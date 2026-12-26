"""Initial URL classification only. NOT a network egress/SSRF implementation."""
from urllib.parse import urlsplit

from app.core.domain import Platform, SourceRequest
from app.core.provider_errors import ProviderError, ProviderErrorCode

HOSTS = {
    Platform.BILIBILI: frozenset({"bilibili.com", "www.bilibili.com", "m.bilibili.com", "b23.tv"}),
    Platform.DOUYIN: frozenset({"douyin.com", "www.douyin.com", "v.douyin.com", "www.iesdouyin.com"}),
    Platform.XIAOHONGSHU: frozenset({
        "xiaohongshu.com", "www.xiaohongshu.com", "xhslink.com", "xhslink.cn",
    }),
    Platform.YOUTUBE: frozenset({"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}),
    Platform.WECHAT: frozenset({"channels.weixin.qq.com"}),
}


def classify_url(url: str) -> SourceRequest:
    # Exact allowlist, HTTPS only. Do not silently rewrite or strip credentials.
    if not url or len(url) > 4096 or not url.isascii() or any(
        c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in url
    ):
        raise ProviderError(ProviderErrorCode.SOURCE_UNSUPPORTED)
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if (
            parsed.scheme != "https" or not host or parsed.username is not None
            or parsed.password is not None or parsed.port not in (None, 443)
            or parsed.fragment or "%" in parsed.netloc
            or parsed.netloc.lower() not in (host, host + ":443")
        ):
            raise ValueError
    except ValueError:
        raise ProviderError(ProviderErrorCode.SOURCE_UNSUPPORTED) from None
    for platform, hosts in HOSTS.items():
        if host in hosts:
            return SourceRequest(platform, url)
    raise ProviderError(ProviderErrorCode.SOURCE_UNSUPPORTED)
