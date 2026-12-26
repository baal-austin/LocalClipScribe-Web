"""Pure extraction of stable identifiers from approved URL shapes.

Short links and unknown shapes require an authorized transport; no redirects
are followed here. No claim is made that a syntactically valid ID exists.
"""
import re
from urllib.parse import parse_qs, urlsplit

from app.core.domain import Platform, SourceRequest
from app.services.sources.url_policy import classify_url


def extract_identity(source: SourceRequest) -> tuple[str, int | None] | None:
    checked = classify_url(source.url)
    if checked.platform != source.platform:
        return None
    parsed = urlsplit(checked.url)
    path = parsed.path
    query = parse_qs(parsed.query)
    if source.platform == Platform.BILIBILI:
        match = re.fullmatch(r"/video/(BV[A-Za-z0-9]{10})/?", path)
        parts = query.get("p", ["1"])
        if match and len(parts) == 1 and re.fullmatch(r"[1-9][0-9]{0,8}", parts[0]):
            return match[1], int(parts[0])
    elif source.platform == Platform.DOUYIN:
        match = re.fullmatch(r"/(?:share/)?(?:video|note)/([0-9]{1,32})/?", path)
        if match:
            return match[1], None
    elif source.platform == Platform.XIAOHONGSHU:
        match = re.fullmatch(r"/(?:explore|discovery/item)/([a-fA-F0-9]{24})/?", path)
        if match:
            return match[1], None
    elif source.platform == Platform.YOUTUBE:
        if "list" in query:
            return None
        ids = query.get("v", []) if path == "/watch" else []
        if parsed.hostname == "youtu.be":
            ids = [path.removeprefix("/")]
        elif path.startswith("/shorts/"):
            ids = [path.removeprefix("/shorts/")]
        if len(ids) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{11}", ids[0]):
            return ids[0], None
    # WeChat deliberately has no personal-account resolver.
    return None
