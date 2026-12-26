"""Bilibili EP downloads. No credentials in URLs, logs, persistent stores or shared caches."""
import hashlib
import http.client
from http.cookies import SimpleCookie
import json
import re
from threading import Lock, Timer
from time import monotonic
from urllib.parse import quote, urlencode, urlsplit

from app.release.media_stream import MediaFailure

PASSPORT = "passport.bilibili.com"
API = "api.bilibili.com"
QR = "/x/passport-login/web/qrcode/"


def episode(url):
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.netloc in ("www.bilibili.com","bilibili.com","m.bilibili.com"):
        match = re.fullmatch(r"/bangumi/play/ep([1-9][0-9]{0,14})/?", parts.path)
        if match:
            return int(match[1])


def request(host, path, params=None, session=None):
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"}
    if session:
        if host != API:
            raise ValueError
        headers["Cookie"] = "SESSDATA=" + session
    conn = http.client.HTTPSConnection(host, timeout=10)
    try:
        conn.request("GET", path + ("?" + urlencode(params) if params else ""), headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError
        payload = json.loads(response.read(6000000))
        if payload.get("code") != 0:
            if payload.get("code") == -101:
                raise MediaFailure("bili expired")
            raise ValueError
        value = None
        if host == PASSPORT and path == QR + "poll":
            for k, v in response.getheaders():
                if k.lower() == "set-cookie":
                    cookie = SimpleCookie(v)
                    if "SESSDATA" in cookie:
                        value = cookie["SESSDATA"].value
        return payload.get("data") or payload.get("result") or {}, value
    except (ValueError, AttributeError, OSError, http.client.HTTPException):
        raise MediaFailure("bili unavailable") from None
    finally:
        conn.close()


class Login:
    def __init__(self):
        self.lock = Lock()
        self.entries = {}

    def _expire(self, key, deadline):
        with self.lock:
            current = self.entries.get(key)
            if current and current[0] == deadline:
                self.entries.pop(key, None)

    def handle(self, key, action):
        now = monotonic()
        with self.lock:
            self.entries = {k:v for k,v in self.entries.items() if v[0] > now}
            current = self.entries.get(key)
            if action == "unlink":
                self.entries.pop(key, None)
                return {"state":"off"}
            if action == "status":
                return {"state":"ready" if current and current[1] == "ready" else "off"}
            if action == "start":
                if len(self.entries) >= 32 or (current and now-current[3]<3):
                    raise MediaFailure("bili busy")
                pending = (now+180,"pending",None,now)
                self.entries[key] = pending
            elif action == "poll":
                if not current:
                    return {"state":"expired"}
                if current[1] == "ready":
                    return {"state":"ready"}
                if now-current[3]<2 or not current[2]:
                    return {"state":"waiting"}
                pending = (*current[:3],now)
                self.entries[key] = pending
            else:
                raise ValueError
        if action == "start":
            import qrcode
            data,_ = request(PASSPORT, QR+"generate")
            url = data.get("url","")
            if urlsplit(url).netloc != "account.bilibili.com" or not url.startswith("https://") or not data.get("qrcode_key"):
                raise MediaFailure("bili unavailable")
            qr = qrcode.QRCode(box_size=4, border=4)
            qr.add_data(url)
            result = {"state":"waiting","matrix":["".join("1" if x else "0" for x in row) for row in qr.get_matrix()]}
            updated = (pending[0],"pending",data["qrcode_key"],now)
        else:
            data,token = request(PASSPORT, QR+"poll", {"qrcode_key":current[2]})
            state = {86101:"waiting",86090:"confirm",86038:"expired",0:"ready"}.get(data.get("code"),"expired")
            if state == "ready":
                if not token:
                    raise MediaFailure("bili expired")
                updated = (now+1800,"ready",token,now)
            else:
                updated = pending if state != "expired" else None
            result = {"state":state}
        with self.lock:
            if self.entries.get(key) is not pending or pending[0] <= monotonic():
                return {"state":"expired"}
            if updated:
                self.entries[key] = updated
                if action == "start" or updated[1] == "ready":
                    timer = Timer(max(0, updated[0]-monotonic()), self._expire, args=(key, updated[0]))
                    timer.daemon = True
                    timer.start()
            else:
                self.entries.pop(key,None)
        return result

    def download(self, key, ep, metadata):
        from app.release.links import audio_track, MediaDenied
        with self.lock:
            current = self.entries.get(key)
        if not current or current[0] <= monotonic() or current[1] != "ready":
            raise MediaFailure("bili login")
        token = current[2]
        season,_ = request(API,"/pgc/view/web/season",{"ep_id":ep},token)
        item = next((x for x in season.get("episodes",[]) if x.get("id")==ep),None)
        if not item:
            raise MediaFailure("bili episode missing")
        allowed = (item.get("rights") or {}).get("allow_download")
        if allowed == 0:
            raise MediaFailure("bili restricted download")
        if allowed != 1:
            raise MediaFailure("bili restricted")
        result,_ = request(API,"/pgc/player/web/playurl",
                           {"ep_id":ep,"cid":int(item["cid"]),"fnval":16,"download":1},token)
        if result.get("is_preview") == 1:
            raise MediaFailure("bili restricted preview")
        if result.get("is_drm") is True:
            raise MediaFailure("bili restricted drm")
        if result.get("is_preview") != 0 or result.get("is_drm") is not False or result.get("code",0)!=0:
            raise MediaFailure("bili restricted")
        duration = int(item.get("duration",0))
        if duration <= 0 or duration > 7200000:
            raise MediaFailure("media too long" if duration else "bili restricted")
        dash = result.get("dash") or {}
        candidates = []
        if float(dash.get("duration",0))*1000 >= duration-3000:
            for track in sorted(dash.get("audio") or [],key=lambda t:t.get("bandwidth",0)):
                candidates.extend([track.get("baseUrl") or track.get("base_url"),*(track.get("backupUrl") or [])])
        direct = result.get("durl") or []
        if len(direct)==1 and int(direct[0].get("length",0)) >= duration-3000:
            candidates.extend([direct[0].get("url"),*(direct[0].get("backup_url") or [])])
        for candidate in [x for x in candidates if x][:5]:
            with self.lock:
                if self.entries.get(key) is not current or monotonic() >= current[0]:
                    raise MediaFailure("bili expired")
            try:
                audio = audio_track(candidate)
            except (MediaDenied,ValueError,OSError,http.client.HTTPException):
                continue
            with self.lock:
                if self.entries.get(key) is not current or monotonic() >= current[0]:
                    raise MediaFailure("bili expired")
            if audio[4:8] == b"ftyp":
                metadata["X-Video-Title"] = quote(f"{season.get('title','')} 第{item.get('title','')}话 {item.get('long_title','')}"[:280])
                return "m4a",audio
        raise MediaFailure("bili audio failed" if any(candidates) else "bili no full track")


def scope(owner, session):
    return str(owner), hashlib.sha256(session.encode()).digest()
