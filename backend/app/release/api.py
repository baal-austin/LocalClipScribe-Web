"""Production ASGI factory. Only Caddy is published."""

import asyncio
import logging
import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.v1.assets import build_assets_router
from app.api.v1.auth import COOKIE, build_auth_router
from app.api.v1.jobs import build_jobs_router
from app.api.v1.private_resources import build_private_router
from app.core.local_limiter import LocalLimiter
from app.release.accounts import SMTP, Accounts
from app.release.config import Limits, Model, connection, media_dir
from app.release.jobs import Jobs, Unavailable
from app.release.ledger import Ledger, online
from app.services.accounts import AuthRejected
from app.services.private_resources import PrivateResources
from app.services.results import Results
from app.services.storage.local import LocalStorage


def create_app():
    return assemble(
        connection("app_runtime"),
        os.environ["SITE_ORIGIN"],
        SMTP(),
        media_dir(),
        Path(os.getenv("WEB_DIST", "/srv/dist")),
        Limits.load(),
        Model.load(),
    )


def assemble(connect, origin, mailer, root, dist, limits, model):
    if not re.fullmatch(r"https://[a-z0-9.-]+(:[0-9]{1,5})?", origin):
        raise ValueError("Canonical HTTPS origin required")
    host = urlsplit(origin).netloc
    app = FastAPI(openapi_url=None)
    storage = LocalStorage(root)
    accounts = Accounts(connect, mailer, limits)
    auth_limit = LocalLimiter(limit=20)
    api_limit = LocalLimiter(limit=240)
    upload_slot = asyncio.Semaphore(1)
    app.include_router(
        build_auth_router(accounts, origin=origin, secure_cookie=True, activation=True)
    )
    app.include_router(
        build_jobs_router(
            Jobs(connect, limits),
            accounts,
            origin=origin,
            results=Results(connect),
            summaries=Ledger(connect, model, limits),
        )
    )
    app.include_router(build_assets_router(connect, accounts, root, origin=origin, limits=limits))
    app.include_router(
        build_private_router(PrivateResources(connect, completed_only=True), accounts, storage)
    )

    @app.get("/health/live")
    def live():
        return {"ok": True}

    @app.get("/health/ready")
    def ready():
        with connect() as db:
            ok = online(db, "text")
        return JSONResponse({"ready": ok}, 200 if ok else 503)

    @app.get("/api/v1/features")
    def features():
        with connect() as db:
            return {
                "production": True,
                "asr": online(db, "whisper"),
                "asr_engine": "whisper",
                "asr_label": "Whisper CPU",
                "summary": "external" if model and online(db, model.policy) else "off",
                "minutes": limits.minutes,
                "megabytes": limits.megabytes,
                "seconds": limits.seconds,
                "days": limits.days,
            }

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "invalid input"}, 422)

    @app.exception_handler(Unavailable)
    async def unavailable(request, exc):
        return JSONResponse({"detail": "ASR offline"}, 503)

    def upload_allowed(token):
        accounts.current_user(token)
        with connect() as db:
            return online(db, "whisper")

    @app.middleware("http")
    async def gate(request: Request, call_next):
        path = request.url.path
        headers = request.headers
        if path not in ("/health/live", "/health/ready") and (
            headers.get("host") != host
            or (request.url.scheme != "https" and headers.get("x-forwarded-proto") != "https")
        ):
            return JSONResponse({}, 403)
        ip = headers.get("x-lcs-client") or (request.client.host if request.client else "unknown")
        if path.startswith("/api/") and not api_limit.allow(ip):
            return JSONResponse({}, 429)
        media = path.rstrip("/") == "/api/v1/assets" and request.method == "POST"
        if request.method not in {"GET", "HEAD"}:
            if headers.get("origin") != origin or headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({}, 403)
            if path.startswith("/api/v1/auth/") and not auth_limit.allow(ip):
                return JSONResponse({}, 429)
            size = headers.get("content-length", "")
            if "transfer-encoding" in headers or not size.isdecimal() or len(size) > 10:
                return JSONResponse({}, 411)
            if int(size) > (limits.megabytes + 1 if media else 1) * 1024**2:
                return JSONResponse({}, 413)
        if media:
            try:
                if not await asyncio.to_thread(upload_allowed, request.cookies.get(COOKIE)):
                    raise Unavailable()
            except (ValueError, AuthRejected):
                return JSONResponse({}, 401)
            except Unavailable:
                return JSONResponse({"detail": "ASR offline"}, 503)
            if upload_slot.locked():
                return JSONResponse({}, 429)
            async with upload_slot:
                if shutil.disk_usage(root).free < int(size) * 2 + limits.free_mb * 1024**2:
                    return JSONResponse({"detail": "disk full"}, 507)
                response = await call_next(request)
        else:
            response = await call_next(request)
        if response.status_code >= 500:
            logging.getLogger(__name__).error("HTTP failure %d", response.status_code)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    app.mount("/", StaticFiles(directory=dist, html=True))
    return app
