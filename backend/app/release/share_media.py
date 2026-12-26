"""Public share pages. Never send browser credentials or follow arbitrary redirects."""
import json
import time
import re
from html.parser import HTMLParser
from urllib.parse import quote, urljoin

from app.core.domain import Platform
from app.services.sources.url_policy import HOSTS
from app.release import links

PAGES = {
    "youtube": HOSTS[Platform.YOUTUBE],
    "tiktok": {"www.tiktok.com","tiktok.com","vm.tiktok.com","vt.tiktok.com"},
    "douyin": HOSTS[Platform.DOUYIN] | {"iesdouyin.com"},
    "red": HOSTS[Platform.XIAOHONGSHU] | {"www.xhslink.com", "www.xhslink.cn"},
    "wechat": HOSTS[Platform.WECHAT] | {"weixin.qq.com"},
}
MEDIA = {
    "youtube": ("googlevideo.com",),
    "tiktok": ("tiktokcdn.com","tiktokv.com","tiktok.com","tiktokcdn-us.com"),
    "douyin": ("douyinvod.com", "douyin.com", "iesdouyin.com", "amemv.com", "bytecdn.cn"),
    "red": ("xhscdn.com", "xiaohongshu.com"),
    "wechat": ("video.qq.com", "finder.video.qq.com", "channels.weixin.qq.com", "qpic.cn"),
}


def platform(host):
    return next((key for key, hosts in PAGES.items() if host in hosts), None)


def system_proxy():
    # Use only the explicitly enabled Windows loopback HTTP proxy.
    import sys
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
                if winreg.QueryValueEx(key, "ProxyEnable")[0] == 1:
                    host = winreg.QueryValueEx(key, "ProxyServer")[0]
                    if re.fullmatch(r"127[.]0[.]0[.]1:[0-9]{2,5}",host):
                        return "http://"+host
        except OSError:
            pass
    return None


def international(url, cap, proxy):
    import httpx
    headers = {"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
               "Accept-Encoding":"identity"}
    try:
        with httpx.stream("GET",url,proxy=proxy,headers=headers,trust_env=False,
                          timeout=20,follow_redirects=False) as response:
            if response.is_redirect:
                raise links.AudioRedirect(response.headers["location"])
            if response.status_code in (500,502,503,504):
                raise ConnectionResetError
            if response.status_code in (401,403,429):
                raise links.MediaDenied
            if response.status_code != 200 or response.headers.get("content-encoding","identity")!="identity":
                raise ValueError
            if cap == links.MAX_MEDIA:
                return links.spool(response.iter_raw(chunk_size=65536),
                                   int(response.headers.get("content-length", "0")))
            data = bytearray()
            started=time.monotonic()
            for chunk in response.iter_raw():
                if time.monotonic()-started>75:
                    raise TimeoutError
                if len(data)+len(chunk)>cap:
                    raise ValueError
                data.extend(chunk)
            return bytes(data)
    except httpx.HTTPError:
        raise ConnectionResetError from None


def read(site, url, media=False):
    for _ in range(4):
        if url.startswith("http://"):
            url = "https://" + url[7:]
        host = links.target(url).hostname
        if media:
            if site == "douyin" and host == "aweme.snssdk.com":
                if links.target(url).path not in ("/aweme/v1/playwm/", "/aweme/v1/play/"):
                    raise ValueError
            elif not any(host == root or host.endswith("." + root) for root in MEDIA[site]):
                raise ValueError
        elif host not in PAGES[site]:
            raise ValueError
        try:
            cap = links.MAX_MEDIA if media else 4_000_000
            proxy = system_proxy() if site in ("youtube","tiktok") else None
            for attempt in range(2):
                try:
                    blob = international(url,cap,proxy) if proxy else links.fetch(url,cap,audio=True,mobile=True)
                    break
                except (ConnectionError,TimeoutError,links.http.client.IncompleteRead):
                    if attempt:
                        raise
                    time.sleep(0.5)
            return url, blob
        except links.AudioRedirect as exc:
            url = urljoin(url, exc.args[0])
    raise ValueError("redirect limit")


class PublicTags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []
        self.title = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        prop = a.get("property") or a.get("name")
        if tag == "meta" and prop == "og:title":
            self.title = a.get("content") or ""
        if tag == "meta" and prop in ("og:video", "og:video:url", "og:video:secure_url"):
            self.urls.append(a.get("content"))
        if tag in ("video", "source"):
            self.urls.append(a.get("src"))


def extract(site, html):
    if site == "youtube":
        match = re.search(r"\bytInitialPlayerResponse\s*=\s*",html)
        if match:
            data,_ = json.JSONDecoder().raw_decode(html[match.end():])
            streams = data.get("streamingData",{})
            formats = streams.get("adaptiveFormats",[]) + streams.get("formats",[])
            formats.sort(key=lambda f: not f.get("mimeType","").startswith("audio/mp4"))
            return data.get("videoDetails",{}).get("title"), [
                f["url"] for f in formats if f.get("url") and
                (f.get("mimeType","").startswith("audio/mp4") or
                 (f.get("audioQuality") and f.get("mimeType","").startswith("video/mp4")))]
    if site == "tiktok":
        match = re.search(r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',html,re.S)
        if match:
            detail = json.loads(match[1])["__DEFAULT_SCOPE__"]["webapp.video-detail"]
            item = detail["itemInfo"]["itemStruct"]
            return item.get("desc"), [item["video"].get("playAddr")]
    key = {"douyin": "_ROUTER_DATA", "red": "__INITIAL_STATE__"}.get(site)
    match = key and re.search(r"window\."+key+r"\s*=\s*(.*?)</script>", html, re.S)
    if match:
        state = json.loads(re.sub(r":undefined(?=[,}])", ":null", match[1].strip().rstrip(";")))
        if site == "red":
            notes = (state.get("note") or {}).get("noteDetailMap") or {}
            note = next((n["note"] for n in notes.values() if n.get("note")), None)
            note = note or state.get("noteData", {}).get("data", {}).get("noteData", {})
            streams = note.get("video", {}).get("media", {}).get("stream", {})
            urls = [v.get("masterUrl") for k in ("h264","h265","av1") for v in streams.get(k, [])]
            if any(urls):
                return note.get("title") or note.get("desc"), urls
        else:
            for page in state.get("loaderData", {}).values():
                if not isinstance(page, dict):
                    continue
                items = (page.get("videoInfoRes") or {}).get("item_list") or []
                if items:
                    return items[0].get("desc"), items[0]["video"]["play_addr"]["url_list"]
    tags = PublicTags()
    tags.feed(html)
    return tags.title, tags.urls


def canonical(site, url):
    from urllib.parse import parse_qs
    u = links.target(url)
    if u.hostname not in PAGES[site]:
        return None
    if site == "youtube":
        vid = parse_qs(u.query).get("v", [""])[0] if u.path == "/watch" else ""
        if u.hostname == "youtu.be":
            vid = u.path[1:]
        elif u.path.startswith("/shorts/"):
            vid = u.path[8:].rstrip("/")
        if re.fullmatch(r"[\w-]{11}", vid, re.ASCII):
            return "https://www.youtube.com/watch?v=" + vid
    if site == "tiktok" and re.fullmatch(r"/@[A-Za-z0-9_.]{1,64}/video/\d{10,22}/?", u.path):
        return "https://www.tiktok.com" + u.path.rstrip("/")


def public_download(site, url, metadata):
    import subprocess
    import sys
    from pathlib import Path
    from tempfile import TemporaryDirectory
    source = canonical(site,url)
    if not source:
        raise ValueError
    # Never pass arbitrary URLs, account cookies, external plugins or user config.
    with TemporaryDirectory(prefix="lcs-public-") as folder:
        root = Path(folder)
        command = [sys.executable,"-I","-m","yt_dlp","--ignore-config","--no-plugin-dirs",
                   "--no-playlist","--max-filesize",str(links.MAX_MEDIA),"--no-progress","--no-cache-dir",
                   "--socket-timeout","15","--retries","1","--extractor-retries","1",
                   "--proxy",system_proxy() or "", "--no-js-runtimes",
                   "--use-extractors",site,"--fixup","never","--no-simulate",
                   "--print-to-file","%(title)s","title.txt",
                   "--print-to-file","%(availability)s","availability.txt",
                   "-f","bestaudio[ext=m4a][protocol=https]/best[ext=mp4][protocol=https]",
                   "-o","media.%(ext)s","--",source]
        try:
            subprocess.run(command,cwd=root,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,timeout=300,check=True,
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except subprocess.CalledProcessError as exc:
            # Never echo command diagnostics, which may include signed media URLs.
            if site=="youtube" and b"sign in to confirm" in (exc.stderr or b"").lower():
                raise links.YouTubeLoginRequired from None
            raise links.MediaDenied from None
        except (subprocess.SubprocessError,OSError):
            raise links.MediaDenied from None
        for ext in ("m4a","mp4"):
            file = root/("media."+ext)
            if not file.is_file():
                continue
            from app.release.media_stream import extract_file
            data=extract_file(file)
            if data[4:8]!=b"ftyp":
                continue
            if metadata is not None and (root/"title.txt").is_file():
                metadata["X-Video-Title"]=quote((root/"title.txt").read_text("utf8",errors="replace").strip()[:280])
            if site=="youtube" and metadata is not None and (root/"availability.txt").is_file() and (root/"availability.txt").read_text("utf8").strip()=="public":
                metadata["X-Verified-Public"]="1"
            return "m4a",data
    raise links.MediaDenied


def captions(site,url,metadata):
    """Only public, timestamped tracks advertised by the platform itself."""
    if site not in ("youtube","tiktok"):
        raise ValueError
    link=canonical(site,url) or url
    _,page=read(site,link)
    html=page.decode("utf8")
    if site=="youtube":
        match=re.search(r"\bytInitialPlayerResponse\s*=\s*",html)
        if not match:
            raise ValueError
        data,_=json.JSONDecoder().raw_decode(html[match.end():])
        title=data.get("videoDetails",{}).get("title")
        tracks=data["captions"]["playerCaptionsTracklistRenderer"]["captionTracks"]
        candidates=[(t.get("languageCode",""),t.get("baseUrl")) for t in tracks]
    else:
        match=re.search(r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',html,re.S)
        if not match:
            raise ValueError
        item=json.loads(match[1])["__DEFAULT_SCOPE__"]["webapp.video-detail"]["itemInfo"]["itemStruct"]
        title=item.get("desc")
        candidates=[(t.get("LanguageCodeName",""),t.get("Url")) for t in item["video"]["subtitleInfos"]]
    from app.services.results import imported
    for lang,src in sorted(candidates,key=lambda pair:not str(pair[0]).startswith("zh"))[:3]:
        if not isinstance(src,str):
            continue
        try:
            if site=="youtube":
                u=links.target(src)
                if u.hostname not in {"www.youtube.com","youtube.com"} or u.path!="/api/timedtext":
                    continue
                src=re.sub(r"([?&])fmt=[^&]*",r"\1fmt=vtt",src) if re.search("[?&]fmt=",src) else src+("&" if u.query else "?")+"fmt=vtt"
            _,raw=read(site,src,site=="tiktok")
            text=raw.decode("utf-8-sig")
            if len(text)>100000:
                continue
            ext="vtt" if text.startswith("WEBVTT") else "srt"
            imported(text,"import_"+ext)
            if metadata is not None:
                metadata["X-Video-Title"]=quote(str(title or "")[:280])
            return ext,text.encode()
        except (links.MediaDenied,ValueError,OSError,links.http.client.HTTPException):
            continue
    raise ValueError("no public captions")


def youtube_status(page,metadata):
    text=page.decode("utf8",errors="replace")
    match=re.search(r"\bytInitialPlayerResponse\s*=\s*",text)
    if not match:
        return
    player,_=json.JSONDecoder().raw_decode(text[match.end():])
    details=player.get("videoDetails") or {}
    if metadata is not None:
        if details.get("title"):
            metadata["X-Video-Title"]=quote(str(details["title"])[:280])
        seconds=str(details.get("lengthSeconds",""))
        if re.fullmatch("[0-9]{1,4}",seconds) and 0<int(seconds)<=7200:
            metadata["X-Video-Seconds"]=seconds
    if (player.get("playabilityStatus") or {}).get("status")=="LOGIN_REQUIRED":
        raise links.YouTubeLoginRequired


def resolve(site, url, metadata, owner=None):
    try:
        return direct(site,url,metadata,owner)
    except links.YouTubeLoginRequired:
        raise
    except (links.MediaDenied,ValueError,OSError,links.http.client.HTTPException,KeyError,TypeError,IndexError,AttributeError):
        if site not in ("youtube","tiktok") or not canonical(site,url):
            raise
        return public_download(site,url,metadata)


def direct(site, url, metadata, owner=None):
    if site=="youtube":
        match = re.fullmatch(r"/shorts/([A-Za-z0-9_-]{11})/?",links.target(url).path)
        if match:
            url = "https://www.youtube.com/shorts/"+match[1]
    source = url
    url, page = read(site, url)
    if site=="youtube":
        youtube_status(page,metadata)
    if site == "douyin":
        match = re.search(r"/video/(\d{1,32})(?:/|$)", links.target(url).path)
        if match and b"_ROUTER_DATA" not in page:
            url, page = read(site, "https://www.iesdouyin.com/share/video/"+match[1]+"/")
    if site=="tiktok" and not canonical(site,source):
        resolved=canonical(site,url)
        if resolved:
            return resolve(site,resolved,metadata,owner)
    title, urls = extract(site, page.decode("utf8"))
    if not any(urls) and site=="wechat" and owner and links.target(source).hostname=="weixin.qq.com":
        from app.release.yuanbao import resolve as authorized
        title, urls = authorized(owner,source.split("?")[0].split("#")[0])
    if site=="youtube" and not any(urls) and match:
        url, page = read(site,"https://www.youtube.com/watch?v="+match[1])
        youtube_status(page,metadata)
        title, urls = extract(site,page.decode("utf8"))
    for candidate in urls[:3]:
        if not candidate:
            continue
        try:
            _, data = read(site, urljoin(url, candidate), True)
        except (links.MediaDenied,ValueError, OSError, links.http.client.HTTPException):
            continue
        if data[4:8] == b"ftyp":
            if metadata is not None:
                metadata["X-Video-Title"] = quote(str(title or "")[:280])
            if site=="youtube" and metadata is not None and re.search(rb'"isUnlisted":\s*false',page) and not re.search(rb'"isUnlisted":\s*true',page):
                metadata["X-Verified-Public"]="1"
            return ("m4a" if isinstance(data, links.ExtractedAudio) else "mp4"), data
    raise ValueError("no public media")
