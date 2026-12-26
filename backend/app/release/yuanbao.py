"""Local Windows only. Each web user has an independent Yuanbao profile."""
import os
import re
import importlib.util
from pathlib import Path
from uuid import UUID


def profile(owner):
    return Path(os.environ["LOCALAPPDATA"])/"LocalClipScribeWeb"/"yuanbao"/str(UUID(str(owner)))


def adapter():
    path = Path(__file__).resolve().parents[3]/"wechat_channels.py"
    spec = importlib.util.spec_from_file_location("lcs_yuanbao", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def resolve(owner, url):
    if not re.fullmatch(r"https://weixin[.]qq[.]com/sph/[A-Za-z0-9_-]{4,80}/?",url):
        raise ValueError
    directory = profile(owner)
    if not (directory/"enabled").is_file():
        raise PermissionError
    try:
        media, _, title, _ = adapter().resolve(url,profile=directory)
        return title, [media]
    except Exception:
        raise PermissionError from None
