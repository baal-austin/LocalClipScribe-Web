"""Local public downloads only. Never index account titles, signed URLs or private media."""

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
from contextlib import closing, contextmanager
from dataclasses import asdict
from time import time
from urllib.parse import parse_qs, unquote

from app.core.domain import Segment, TranscriptOrigin, TranscriptResult

ASR_VERSION = "speaker-v2:"
locks = [threading.Lock() for _ in range(64)]


def identity(url):
    from app.release.links import target
    from app.release.share_media import platform, canonical

    u = target(url)
    site = platform(u.hostname)
    if site in ("youtube", "tiktok"):
        link = canonical(site, url)
        if link:
            return site, link
    if u.hostname in {"www.bilibili.com", "bilibili.com"} and re.fullmatch(
        r"/video/BV[a-zA-Z0-9]{10}/?", u.path
    ):
        page = int(parse_qs(u.query).get("p", ["1"])[0])
        return "bilibili", "https://www.bilibili.com" + u.path.rstrip("/") + "?p=" + str(page)
    if (
        site in ("red", "douyin")
        and re.fullmatch(r"/(?:o/|video/|explore/|discovery/item/)?[a-zA-Z0-9_-]{5,64}/?", u.path)
        and not u.query
    ):
        return site, "https://" + u.hostname + u.path


@contextmanager
def database():
    with closing(sqlite3.connect(os.environ["LCS_PUBLIC_INDEX"], timeout=8)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS media(
            url TEXT, kind TEXT, site TEXT, title TEXT, ext TEXT, digest TEXT,
            data BLOB, created REAL, PRIMARY KEY(url,kind))""")
        db.execute("""CREATE TABLE IF NOT EXISTS transcripts(
            digest TEXT, engine TEXT, value TEXT, created REAL, PRIMARY KEY(digest,engine))""")
        db.execute("""CREATE TABLE IF NOT EXISTS hits(
            job TEXT PRIMARY KEY, site TEXT, url TEXT, title TEXT)""")
        yield db


def fetch(url, kind, metadata, load):
    key = identity(url) if os.getenv("LCS_PUBLIC_INDEX") else None
    if not key:
        return load()
    site, link = key
    with locks[hash(link) % len(locks)]:
        try:
            with database() as db:
                db.execute("DELETE FROM media WHERE created<?", (time() - 86400,))
                row = db.execute(
                    "SELECT ext,data,title,digest FROM media WHERE url=? AND kind=?", (link, kind)
                ).fetchone()
                if row and hashlib.sha256(row[1]).hexdigest() == row[3]:
                    metadata.update({"X-Video-Title": row[2], "X-Public-Cache": "hit"})
                    return row[:2]
        except sqlite3.Error:
            logging.warning("Public cache unavailable")
        ext, data = load()
        if site == "youtube" and metadata.pop("X-Verified-Public", None) != "1":
            return ext, data
        try:
            with database() as db:
                db.execute(
                    "INSERT OR REPLACE INTO media VALUES(?,?,?,?,?,?,?,?)",
                    (
                        link,
                        kind,
                        site,
                        metadata.get("X-Video-Title", ""),
                        ext,
                        hashlib.sha256(data).hexdigest(),
                        data,
                        time(),
                    ),
                )
                db.execute("""DELETE FROM media WHERE rowid IN (SELECT id FROM
                    (SELECT rowid id,sum(length(data)) OVER(ORDER BY created DESC) total FROM media)
                    WHERE total>268435456)""")
        except sqlite3.Error:
            logging.warning("Public cache write failed")
        return ext, data


def lookup(digest, engine):
    if not os.getenv("LCS_PUBLIC_INDEX"):
        return
    try:
        with database() as db:
            row = db.execute(
                """SELECT value FROM transcripts WHERE digest=? AND engine=? AND created>?
                AND EXISTS(SELECT 1 FROM media WHERE digest=? AND created>?)""",
                (digest, ASR_VERSION + engine, time() - 86400, digest, time() - 86400),
            ).fetchone()
            if row:
                value = json.loads(row[0])
                value["segments"] = tuple(Segment(**s) for s in value["segments"])
                value["origin"] = TranscriptOrigin(value["origin"])
                return TranscriptResult(**value)
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        logging.warning("Public transcript unavailable")


def completed(digest, engine, result, job, url):
    if not os.getenv("LCS_PUBLIC_INDEX"):
        return
    try:
        with database() as db:
            db.execute("DELETE FROM transcripts WHERE created<?", (time() - 86400,))
            key = identity(url) if url else None
            if not key:
                return
            row = db.execute(
                "SELECT site,url,title FROM media WHERE digest=? AND url=? AND created>?",
                (digest, key[1], time() - 86400),
            ).fetchone()
            if row:
                db.execute("INSERT OR IGNORE INTO hits VALUES(?,?,?,?)", (str(job), *row))
                if result and len(result.text) <= 200000 and len(result.segments) <= 10000:
                    db.execute(
                        "INSERT OR REPLACE INTO transcripts VALUES(?,?,?,?)",
                        (digest, ASR_VERSION + engine, json.dumps(asdict(result), ensure_ascii=False), time()),
                    )
                    db.execute(
                        "DELETE FROM transcripts WHERE rowid IN (SELECT rowid FROM transcripts ORDER BY created DESC LIMIT -1 OFFSET 64)"
                    )
    except (sqlite3.Error, TypeError, ValueError):
        logging.warning("Public result not indexed")


def top():
    if not os.getenv("LCS_PUBLIC_INDEX"):
        return []
    with database() as db:
        rows = db.execute("""WITH totals AS (SELECT site,url,max(title) title,count(*) n FROM hits GROUP BY site,url)
            SELECT site,url,title,n FROM (SELECT *,row_number() OVER(PARTITION BY site ORDER BY n DESC,url) pos FROM totals)
            WHERE pos<=10 ORDER BY site,pos""")
        return [
            dict(site=s, url=url, title=unquote(title) or url, count=n) for s, url, title, n in rows
        ]

def personal(rows):
    """Only used inside the authenticated owner's RLS scope. Never publish private titles."""
    groups = {}
    for url, title in rows:
        try:
            from app.release.links import target
            u = target(url)
            if u.hostname == "weixin.qq.com" and re.fullmatch(r"/sph/[a-zA-Z0-9_-]+/?", u.path):
                key = ("weixin", "https://weixin.qq.com" + u.path.rstrip("/"))
            elif u.hostname in ("www.bilibili.com", "bilibili.com") and re.fullmatch(
                r"/bangumi/play/ep[0-9]+/?", u.path
            ):
                key = ("bilibili", "https://www.bilibili.com" + u.path.rstrip("/"))
            else:
                key = identity(url)
            if not key:
                continue
        except (ValueError, TypeError):
            continue
        site, link = key
        group = groups.setdefault(site, {})
        entry = group.setdefault(link, dict(site=site, url=link, title=title or link, count=0))
        entry["count"] += 1
    return [item for group in groups.values()
            for item in sorted(group.values(), key=lambda x: -x["count"])[:10]]
