"""Public HTTPS media only. Restricted audio redirects, cookies, local DNS targets or proxy."""

import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from threading import BoundedSemaphore
from urllib.parse import urlsplit, urlunsplit

from fastapi import HTTPException, Response

from app.core.local_limiter import LocalLimiter
from app.release.media_stream import MAX_MEDIA, ExtractedAudio, MediaFailure, spool

slots = BoundedSemaphore(2)
limit = LocalLimiter(10)
AUDIO = {"mp3", "wav", "m4a", "ogg", "flac", "aac", "opus"}
SUBS = {"srt", "vtt", "lrc"}


def target(url):
    u = urlsplit(url)
    if (
        u.scheme != "https"
        or not u.hostname
        or u.netloc != u.hostname
        or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,24}", u.hostname)
        or any(ord(c) < 33 or ord(c) > 126 or c == "\\" for c in url)
    ):
        raise ValueError
    return u


class MediaDenied(Exception):
    pass


class YouTubeLoginRequired(MediaDenied):
    """The public player requests interactive sign-in."""


class AudioRedirect(Exception):
    pass


def audio_track(url):
    for _ in range(3):
        host = target(url).hostname
        if not (host.endswith((".bilivideo.com", ".bilivideo.cn")) or
                re.fullmatch(r"upos-[a-z0-9-]+\.solseed\.cn|zz[0-9]+\.yirujs\.com", host)):
            raise ValueError
        try:
            return fetch(url, MAX_MEDIA, True, audio=True)
        except AudioRedirect as redirect:
            url = redirect.args[0]
    raise ValueError("redirect limit")


def fetch(url, cap, bili=False, *, audio=False, mobile=False):
    u = target(url)
    host = u.hostname
    addresses = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
    ip = ipaddress.ip_address(addresses[0][4][0])
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        raise ValueError
    # Pin the TCP peer while preserving the original hostname for TLS and Host.
    conn = http.client.HTTPSConnection(host, timeout=8, context=ssl.create_default_context())
    start = time.monotonic()
    try:
        with socket.create_connection((str(ip), 443), timeout=8) as tcp:
            conn.sock = ssl.create_default_context().wrap_socket(tcp, server_hostname=host)
            conn.auto_open = False
            headers = {"User-Agent": "Mozilla/5.0 LocalClipScribe/1.0"}
            if mobile:
                headers["User-Agent"] = "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"
            if bili:
                headers["Referer"] = "https://www.bilibili.com/"
            conn.request("GET", urlunsplit(("", "", u.path or "/", u.query, "")), headers=headers)
            response = conn.getresponse()
            if audio and response.status in (301,302,303,307,308):
                raise AudioRedirect(response.getheader("Location", ""))
            if response.status in (401,403,429):
                raise MediaDenied
            if response.status in (500,502,503,504):
                raise ConnectionResetError
            if response.status == 200 and cap == MAX_MEDIA:
                return spool(iter(lambda: response.read1(65536), b""),
                             int(response.getheader("Content-Length", "0")))
            if response.status != 200 or int(response.getheader("Content-Length", "0")) > cap:
                raise ValueError
            data = bytearray()
            while time.monotonic() - start < 60:
                block = response.read1(65536)
                if not block:
                    if not data or response.length:
                        raise ValueError
                    return bytes(data)
                data.extend(block)
                if len(data) > cap:
                    raise ValueError
            raise TimeoutError
    finally:
        conn.close()


def resource(url, kind, metadata=None, owner=None):
    u = target(url)
    from app.release.share_media import platform, resolve
    site = platform(u.hostname)
    if site:
        if kind != "audio":
            from app.release.share_media import captions
            return captions(site,url,metadata)
        return resolve(site, url, metadata, owner)
    if kind == "audio" and u.path.lower().endswith(".mp4"):
        data = fetch(url, MAX_MEDIA)
        if data[4:8] != b"ftyp":
            raise ValueError
        return ("m4a" if isinstance(data, ExtractedAudio) else "mp4"), data
    match = re.fullmatch(r"/video/(BV[a-zA-Z0-9]{10})/?", u.path)
    if u.hostname=="b23.tv" and re.fullmatch(r"/[A-Za-z0-9_-]{4,40}/?",u.path):
        try:
            fetch(url,100000,True,audio=True)
        except AudioRedirect as redirect:
            location=redirect.args[0]
            if target(location).hostname in {"www.bilibili.com","m.bilibili.com","bilibili.com"}:
                return resource(location,kind,metadata,owner)
        raise ValueError
    if u.hostname in {"www.bilibili.com", "m.bilibili.com","bilibili.com"} and match:
        from urllib.parse import parse_qs

        bv = match[1]
        page = int(parse_qs(u.query).get("p", ["1"])[0])

        def api(path):
            for attempt in range(2):
                try:
                    result = json.loads(fetch("https://api.bilibili.com/x/" + path, 2_000_000, True))
                    break
                except (ConnectionError,TimeoutError,http.client.IncompleteRead):
                    if attempt:
                        raise
                    time.sleep(0.5)
            if result.get("code") != 0:
                raise ValueError
            return result["data"]

        info = api("web-interface/view?bvid=" + bv)
        pages = info["pages"]
        if metadata is not None:
            from urllib.parse import quote
            metadata["X-Video-Title"] = quote(str(info.get("title",""))[:280])
        if not 1 <= page <= len(pages):
            raise ValueError
        query = f"?bvid={bv}&cid={int(pages[page - 1]['cid'])}"
        if kind == "audio":
            tracks = api("player/playurl" + query + "&fnval=16")["dash"]["audio"]
            seen = set()
            deadline = time.monotonic()+75
            for track in sorted(tracks, key=lambda t:int(t["bandwidth"]))[:3]:
                for candidate in [track["baseUrl"], *(track.get("backupUrl") or [])][:5]:
                    if candidate in seen or time.monotonic() >= deadline:
                        continue
                    seen.add(candidate)
                    try:
                        data = audio_track(candidate)
                        if data[4:8] == b"ftyp":
                            return "m4a", data
                    except (MediaDenied,OSError,ValueError,http.client.HTTPException):
                        continue
            raise ValueError("No available public audio track")
        tracks = api("player/v2" + query)["subtitle"]["subtitles"]
        link = tracks[0]["subtitle_url"]
        link = "https:" + link if link.startswith("//") else link
        if not target(link).hostname.endswith(".hdslb.com"):
            raise ValueError
        rows = json.loads(fetch(link, 2_000_000, True))["body"]

        def stamp(sec):
            ms = round(float(sec) * 1000)
            if not 0 <= ms <= 86400000:
                raise ValueError
            return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"

        if not rows:
            raise ValueError
        return "srt", "\n\n".join(
            f"{i}\n{stamp(r['from'])} --> {stamp(r['to'])}\n{r['content']}"
            for i, r in enumerate(rows, 1)
        ).encode()
    ext = u.path.rsplit(".", 1)[-1].lower()
    if ext not in (AUDIO if kind == "audio" else SUBS):
        raise ValueError
    data = fetch(url, MAX_MEDIA if kind == "audio" else 2_000_000)
    return ("m4a" if isinstance(data, ExtractedAudio) else ext), data


def download(owner, url, kind, *, private=None, fresh=False):
    if not limit.allow(owner):
        raise HTTPException(429,"rate limit")
    if not slots.acquire(timeout=3):
        raise HTTPException(503,"media busy")
    try:
        metadata = {}
        from app.release.catalogue import fetch as cached
        if private:
            ext, body = private(metadata)
        elif fresh and kind == "audio":
            ext, body = resource(url, kind, metadata, owner)
        else:
            ext, body = cached(url,kind,metadata,lambda: resource(url, "subtitles" if kind == "track" else kind, metadata, owner))
        if kind == "track":
            from app.services.results import imported
            text = body.decode("utf-8-sig")
            if len(text)>100000 or not imported(text,"import_"+ext):
                raise ValueError
            body = text.encode("utf-8")
        return Response(
            body,
            media_type="application/x-lcs-bytes",
            headers={
                **metadata, "X-Media-Extension": ext,
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except MediaFailure as exc:
        raise HTTPException(422, str(exc)) from None
    except TimeoutError:
        raise HTTPException(422, "media timeout") from None
    except YouTubeLoginRequired:
        hints = {k: v for k,v in metadata.items() if k in {"X-Video-Title","X-Video-Seconds"}}
        raise HTTPException(422, "youtube login required",headers=hints) from None
    except MediaDenied:
        raise HTTPException(422, "platform denied media") from None
    except PermissionError:
        raise HTTPException(403, "yuanbao authorization required") from None
    except ConnectionResetError:
        raise HTTPException(502, "platform connection reset") from None
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        OSError,
        http.client.HTTPException,
        OverflowError, AttributeError, RecursionError, StopIteration,
    ):
        raise HTTPException(422, "public media unavailable") from None
    finally:
        slots.release()
