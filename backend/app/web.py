"""Loopback website with a text-only queue consumer and same-origin API."""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.v1.assets import build_assets_router
from app.api.v1.auth import COOKIE, build_auth_router
from app.api.v1.jobs import build_jobs_router
from app.api.v1.private_resources import build_private_router
from app.core.local_limiter import LocalLimiter
from app.release import compute
from app.release.config import Limits
from app.release.jobs import Jobs, Unavailable
from app.release.ledger import online
from app.release.local import (
    LocalLedger,
    OfflineJobs,
    asr_online,
    cpu_online,
    enabled,
    local_model,
)
from app.services.accounts import AccountService, AuthRejected
from app.services.private_resources import PrivateResources
from app.services.results import Results
from app.services.storage.local import LocalStorage
from app.services.summaries import Summaries
from app.workers.queue import Queue

ORIGIN = "http://127.0.0.1:8788"


def index_track(queue,claim):
    import hashlib
    import os
    from app.release.catalogue import completed
    if os.getenv("LCS_PUBLIC_INDEX"):
        with queue.connect() as db, db.transaction():
            db.execute("SELECT set_config('app.user_id', %s, true)", (str(claim.user_id),))
            row=db.execute("""SELECT j.source_url,d.body FROM jobs j
                JOIN documents d ON d.job_id=j.id AND d.user_id=j.user_id
                WHERE j.id=%s AND j.user_id=%s AND j.source_url IS NOT NULL
                AND j.source_type='text' AND j.deleted_at IS NULL AND j.state='completed' AND d.kind='raw' AND d.origin IN ('import_srt','import_vtt')""",(claim.job_id,claim.user_id)).fetchone()
        if row:
            completed(hashlib.sha256(row[1].encode()).hexdigest(),"track",None,claim.job_id,row[0])


async def consume(queue):
    # web_text RLS restricts both recovery and claims to manual text.
    ticks = 0
    while True:
        try:
            if ticks % 30 == 0:
                await asyncio.to_thread(queue.recover)
            ticks += 1
            claim = await asyncio.to_thread(queue.claim, "text")
            if claim:
                state = await asyncio.to_thread(queue.finish_text, claim)
                if state=="completed":
                    await asyncio.to_thread(index_track,queue,claim)
                continue
        except Exception:
            logging.getLogger(__name__).exception("Text queue unavailable")
            await asyncio.sleep(4)
        await asyncio.sleep(1)


def create_web(connect, text_connect, storage, invite, mailer, dist, *, v1=False, cpu=False):
    if len(invite) < 32:
        raise ValueError("Missing web invitation")

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(consume(Queue(text_connect)))
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(lifespan=lifespan, openapi_url=None)
    accounts = AccountService(connect, mailer)
    limits = Limits.load()
    model = app.state.summary_model = local_model() if v1 else None

    def available_check(db, selected):
        if selected == "whisper":
            return cpu and cpu_online(db) and enabled(db, selected)
        return selected == "paraformer" and enabled(db, selected)

    def engines():
        if not v1:
            return {"whisper": False, "paraformer": False}
        with connect() as db:
            return {name: available_check(db, name) for name in ("whisper", "paraformer")}

    def ready(selected):
        status = engines()
        return any(status.values()) if selected is None else status.get(selected, False)

    @app.exception_handler(Unavailable)
    async def unavailable(request, exc):
        return JSONResponse({"detail": "ASR offline"}, 503, headers={"Cache-Control": "no-store"})

    app.include_router(
        build_auth_router(
            accounts, origin=ORIGIN, secure_cookie=False, invite=invite, limiter=LocalLimiter()
        )
    )
    app.state.organizer = LocalLedger(connect, model, limits) if v1 else Summaries(connect)
    app.include_router(
        build_jobs_router(
            Jobs(connect, limits, engine="whisper" if cpu else "paraformer", ready=available_check)
            if v1
            else OfflineJobs(connect, active_limit=limits.queued),
            accounts,
            origin=ORIGIN,
            results=Results(connect),
            summaries=app.state.organizer,
        )
    )
    app.include_router(
        build_assets_router(connect, accounts, storage, origin=ORIGIN, limits=limits)
    )
    app.include_router(
        build_private_router(
            PrivateResources(connect, completed_only=True), accounts, LocalStorage(storage)
        )
    )

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "invalid input"}, 422)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        headers = request.headers
        if headers.get("host") != ORIGIN.split("//")[1]:
            return JSONResponse({}, 403)
        if request.method not in {"GET", "HEAD"}:
            if headers.get("origin") != ORIGIN:
                return JSONResponse({}, 403)
            media = request.url.path.rstrip("/") == "/api/v1/assets"
            size = headers.get("content-length", "")
            if "transfer-encoding" in headers or not size.isdecimal() or len(size) > 10:
                return JSONResponse({}, 411)
            if int(size) > (501 * 1024**2 if media else 1024**2):
                return JSONResponse({}, 413)
            if media:
                # Authenticate before Starlette spools multipart data to disk.
                try:
                    await asyncio.to_thread(accounts.current_user, request.cookies.get(COOKIE))
                except (ValueError, AuthRejected):
                    return JSONResponse({}, 401)
                if not await asyncio.to_thread(ready, request.query_params.get("engine")):
                    return await unavailable(request, None)
        response = await call_next(request)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        return response

    if v1:
        from fastapi import HTTPException

        from app.release.links import download
        from app.release.bili_login import Login, scope, episode
        from app.release.media_stream import MediaFailure
        bili = Login()
        qr_limit = LocalLimiter(6)

        @app.get("/api/v1/top")
        def top(request: Request, mine: bool = False):
            try:
                owner = accounts.current_user(request.cookies.get(COOKIE))["id"]
            except (AuthRejected, ValueError):
                raise HTTPException(401, "login required") from None
            from app.release.catalogue import top as ranking
            if mine:
                from app.release.catalogue import personal
                with Results(connect)._db(owner) as db:
                    rows = db.execute("""SELECT source_url,title FROM jobs
                        WHERE user_id=%s AND state='completed' AND deleted_at IS NULL
                        AND source_url IS NOT NULL ORDER BY created_at DESC,id DESC""", (owner,))
                    return personal(rows)
            return ranking()

        @app.post("/api/v1/public-media")
        def public_media(request: Request, body: dict):
            try:
                owner = accounts.current_user(request.cookies.get(COOKIE))["id"]
            except (AuthRejected, ValueError):
                raise HTTPException(401, "login required") from None
            key = scope(owner, request.cookies[COOKIE])
            if body.get("kind") == "bili-login":
                action = body.get("action")
                if action not in ("start","status","poll","unlink"):
                    raise HTTPException(422,"invalid action")
                if action == "start" and not qr_limit.allow(owner):
                    raise HTTPException(429,"rate limit")
                try:
                    return bili.handle(key, action)
                except MediaFailure as exc:
                    raise HTTPException(422, str(exc)) from None
            url, kind = body.get("url"), body.get("kind")
            if not isinstance(url, str) or len(url) > 2048 or kind not in ("audio", "subtitles", "track"):
                raise HTTPException(422, "invalid input")
            try:
                ep = episode(url)
            except ValueError:
                raise HTTPException(422, "invalid input") from None
            if ep and kind == "audio":
                return download(owner,url,kind,private=lambda meta:bili.download(key,ep,meta))
            return download(owner, url, kind, fresh=body.get("fresh") is True)

    @app.get("/api/v1/features")
    def features():
        summary = "off" if v1 else "simulation"
        if model:
            with connect() as db:
                if online(db, model.policy) and (not model.local or enabled(db, "qwen")):
                    summary = "local" if model.local else "external"
        status = engines()
        multi = standby = False
        routes = []
        if v1:
            with connect() as db:
                multi = asr_online(db, "gpu:multi")
                standby = asr_online(db, "gpu:standby")
                if multi:
                    policy = compute.current()
                    for name in ("whisper", "qwen"):
                        wait = policy.mode(name) == "gpu" or policy.priority == "prefer"
                        marker = "gpu:fit:" if wait else "gpu:auto:"
                        if policy.permits(name, "gpu") and online(db, marker + name):
                            routes.append(name)
        available = any(status.values())
        engine = "paraformer" if status["paraformer"] or not cpu else "whisper"
        return {
            "production": False,
            "asr_engines": status,
            "gpu_multi": multi,
            "gpu_standby": standby,
            "gpu_routes": routes,
            "asr_engine": engine,
            "asr_label": ("Whisper GPU" if "whisper" in routes else "Whisper CPU") if engine == "whisper" else "Paraformer D2-A",
            "asr_reason": None
            if available
            else "CPU 转写服务未就绪，已暂停上传。"
            if cpu
            else "GPU 未获有效授权或转写服务离线，已暂停上传。",
            "asr": available,
            "summary": summary,
            "minutes": limits.minutes,
            "megabytes": limits.megabytes,
            "seconds": limits.seconds,
            "days": limits.days,
        }

    app.mount("/", StaticFiles(directory=dist, html=True))
    return app
