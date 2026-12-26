"""Resolve a WeChat Channels share link with a locally authorized Yuanbao session.

The public sph preview only contains a cover. This module stores login state in
an isolated Chrome profile and reads its cookies through that same browser. No
cookie value is written into source files, logs, or the GitHub repository.
"""

import secrets
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import requests
from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / 'yuanbao-profile'
CHROME = Path(r'C:\Program Files\Google\Chrome\Application\chrome.exe')
YUANBAO = 'https://yuanbao.tencent.com/'
PARSE_API = YUANBAO + 'api/weixin/get_parse_result'
FEED_API = 'https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
              'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
COOKIE_NAMES = {'hy_user', 'hy_token', 'hy_source'}
PROFILE_LOCK = threading.Lock()


def authorization_cookie(profile=PROFILE):
    """Read only Yuanbao authorization cookies from the isolated profile."""
    if not CHROME.is_file():
        raise FileNotFoundError('找不到 Chrome，无法使用腾讯元宝登录')
    if not profile.is_dir():
        raise RuntimeError('尚未登录腾讯元宝；请先运行“登录腾讯元宝.bat”')
    # Two queued links may resolve concurrently; Chrome cannot open one profile twice.
    with PROFILE_LOCK:
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(profile), executable_path=str(CHROME), headless=True)
            try:
                cookies = context.cookies([YUANBAO])
            finally:
                context.close()
    values = {item['name']: item['value'] for item in cookies
              if item.get('name') in COOKIE_NAMES and item.get('value')}
    if not {'hy_user', 'hy_token'} <= values.keys():
        raise RuntimeError('腾讯元宝登录已失效；请重新运行“登录腾讯元宝.bat”')
    return '; '.join(f'{name}={value}' for name, value in values.items())


def login(timeout_seconds=300, *, profile=PROFILE):
    """Open a visible, separate Chrome window for one-time user QR login."""
    if not CHROME.is_file():
        raise FileNotFoundError('找不到 Chrome')
    profile.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_seconds
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(profile), executable_path=str(CHROME), headless=False)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(YUANBAO, wait_until='domcontentloaded', timeout=60000)
            while time.monotonic() < deadline:
                names = {item['name'] for item in context.cookies([YUANBAO])}
                if {'hy_user', 'hy_token'} <= names:
                    return True
                page.wait_for_timeout(2000)
            raise TimeoutError('等待腾讯元宝扫码登录超时；请重新运行登录程序')
        finally:
            context.close()


def resolve(source, *, profile=PROFILE):
    """Exchange a share link for a signed video URL using Yuanbao and Finder."""
    cookie = authorization_cookie(profile)
    session = requests.Session()
    session.trust_env = False
    session.headers.update({'User-Agent': USER_AGENT, 'Accept': 'application/json'})
    parsed = session.post(PARSE_API,
                          json={'type': 'video_channel_url', 'url': source, 'scene': 1},
                          headers={'Cookie': cookie, 'Origin': YUANBAO.rstrip('/'),
                                   'Referer': YUANBAO, 'X-Requested-With': 'XMLHttpRequest',
                                   'X-Language': 'zh-CN', 'X-Platform': 'mac',
                                   'X-Source': 'web', 'X-Web-Third-Source': 'main'}, timeout=30, allow_redirects=False)
    parsed.raise_for_status()
    payload = parsed.json()
    if payload.get('code') not in (None, 0, 200):
        raise RuntimeError('腾讯元宝解析失败；登录可能已过期，请重新运行“登录腾讯元宝.bat”')
    data = payload.get('data') or {}
    playable = data.get('playable_url') or ''
    query = parse_qs(urlsplit(playable).query)
    token = (query.get('token') or [''])[0]
    export_id = (query.get('eid') or [data.get('wx_export_id') or ''])[0]
    if not token or not export_id:
        raise RuntimeError('腾讯元宝没有返回完整的视频号访问凭证；请检查链接和登录状态')

    rid = f'{int(time.time()):x}-{secrets.token_hex(4)}'
    referer = ('https://channels.weixin.qq.com/finder-preview/pages/feed'
               '?entry_card_type=48&comment_scene=39&appid=0'
               f'&token={quote(token, safe="")}&entry_scene=0&eid={quote(export_id, safe="")}')
    response = session.post(FEED_API,
                            params={'_rid': rid,
                                    '_pageUrl': 'https://channels.weixin.qq.com/finder-preview/pages/feed'},
                            json={'baseReq': {'generalToken': token}, 'exportId': export_id},
                            headers={'Origin': 'https://channels.weixin.qq.com',
                                     'Referer': referer, 'Content-Type': 'application/json'},
                            timeout=30, allow_redirects=False)
    response.raise_for_status()
    result = response.json()
    for _ in range(4):
        if isinstance(result, dict) and isinstance(result.get('feedInfo'), dict):
            break
        result = result.get('data') if isinstance(result, dict) else None
    if not isinstance(result, dict) or not isinstance(result.get('feedInfo'), dict):
        raise RuntimeError('视频号没有返回作品详情；链接可能失效或需要重新登录')
    feed = result['feedInfo']
    media_url = next((url for url in (
        (feed.get('h264VideoInfo') or {}).get('videoUrl'), feed.get('videoUrl'),
        (feed.get('h265VideoInfo') or {}).get('videoUrl'), feed.get('originVideoUrl'))
        if isinstance(url, str) and url.startswith(('https://', 'http://'))), None)
    if not media_url:
        raise RuntimeError('视频号作品详情没有可下载的视频音频')
    video_id = parse_qs(urlsplit(source).query).get('id', [urlsplit(source).path.rstrip('/').split('/')[-1]])[0]
    title = feed.get('description') or '微信视频号视频'
    return media_url, video_id, title, feed
