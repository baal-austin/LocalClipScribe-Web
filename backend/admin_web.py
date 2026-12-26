"""Local administrator UI. No shared cookies, CORS or arbitrary SQL endpoint."""

import secrets
import subprocess
import time
from typing import Literal
from uuid import UUID

import psycopg
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import admin_local
from app.core.local_limiter import LocalLimiter
from app.release import compute
from app.release.local import asr_online, cpu_online
from app.release.ledger import online
from start_web import BASE, HOME, connect, secret

ORIGIN = "http://127.0.0.1:8787"


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["enable", "disable", "limits", "cancel", "issue", "revoke", "signout", "purge"]
    id: str = Field(default="", max_length=64)
    minutes: int = Field(default=0, ge=0, le=1440)
    summaries: int = Field(default=0, ge=0, le=500)
    storage: int = Field(default=0, ge=0, le=102400)


def telemetry():
    from app.release.single_gpu import smi
    try:
        name, total, free = smi("--query-gpu=name,memory.total,memory.free").split(",")
        total, free = (int(x.strip().removesuffix(" MiB")) for x in (total, free))
        if 0 <= free <= total and total > 0:
            return dict(name=name.strip(), total=total, free=free)
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    return None


def build(key, dist=None, *, profile=None):
    profile = profile or HOME / "compute.json"
    if len(key) < 32 or not key.isascii():
        raise ValueError("Invalid admin key")
    app = FastAPI(openapi_url=None)
    limiter = LocalLimiter(10)
    sessions = {}

    @app.middleware("http")
    async def gate(request: Request, call_next):
        h = request.headers
        if h.get("host") != "127.0.0.1:8787" or h.get("origin", ORIGIN) != ORIGIN:
            return JSONResponse({}, 403)
        if request.method == "POST":
            if h.get("origin") != ORIGIN or h.get("content-type") != "application/json":
                return JSONResponse({}, 403)
            size = h.get("content-length", "")
            if "transfer-encoding" in h or not size.isdigit() or len(size) > 4 or int(size) > 2048:
                return JSONResponse({}, 413)
        path = request.url.path
        if path.startswith("/api/"):
            token = h.get("authorization", "").removeprefix("Bearer ")
            if path == "/api/login":
                if not limiter.allow("login"):
                    return JSONResponse({}, 429)
                if not token.isascii() or not secrets.compare_digest(token, key):
                    return JSONResponse({}, 401)
            elif sessions.get(token, 0) <= time.monotonic():
                return JSONResponse({}, 401)
            request.state.token = token
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'",
                "Referrer-Policy": "no-referrer",
            }
        )
        return response

    @app.post("/api/login")
    async def login():
        sessions.clear()
        token = secrets.token_urlsafe(32)
        sessions[token] = time.monotonic() + 1800
        return {"token": token}

    @app.get("/api/compute")
    def compute_status():
        with connect("web_owner") as db:
            live = asr_online(db, "gpu:multi")
            standby = asr_online(db, "gpu:standby")
            routes = [name for name in ("whisper", "qwen")
                      if live and online(db, "gpu:auto:" + name)]
            if asr_online(db):
                routes.append("paraformer")
            cpu = cpu_online(db)
            running = db.execute("""SELECT
                (SELECT count(*) FROM jobs WHERE state='running' AND source_type='upload'),
                (SELECT count(*) FROM summary_runs WHERE state='running')""").fetchone()
        return dict(policy=compute.read(profile), device=telemetry(), worker=live, standby=standby,
                    cpu=cpu, routes=routes, running=running)

    @app.post("/api/compute")
    def update_compute(body: compute.Policy):
        with connect("web_owner") as db:
            # Fence the same claim boundary used by CPU, GPU and local summaries.
            db.execute("SELECT pg_advisory_xact_lock(780016)")
            waiting = db.execute("""SELECT asr_engine FROM jobs WHERE state='queued'
                AND source_type='upload' AND deleted_at IS NULL
                UNION SELECT 'qwen' FROM summary_runs WHERE state='queued'
                UNION SELECT 'qwen' FROM jobs WHERE auto_policy IS NOT NULL
                AND state IN ('running','queued','completed') AND deleted_at IS NULL""").fetchall()
            previous = compute.read(profile)
            for (name,) in waiting:
                if name not in ("paraformer", "whisper", "qwen"):
                    continue
                if previous.mode(name) != body.mode(name) and (
                    body.mode(name) == "off" or
                    (body.mode(name) == "gpu" and not asr_online(db, "gpu:fit:" + name))
                ):
                    raise HTTPException(409, "pending work")
            compute.save(profile, body)
        return body

    @app.get("/api/data")
    def data():
        users, tasks = admin_local.overview()
        with connect("web_owner") as db:
            codes = db.execute("""SELECT digest,minutes,summaries,email,redeemed_on FROM quota_codes
                LEFT JOIN users ON users.id=redeemed_by ORDER BY redeemed_on DESC,digest""").fetchall()
        return dict(users=users, tasks=tasks, codes=codes)

    @app.get("/api/content/{job_id}")
    def content(job_id: UUID):
        with connect("web_owner") as db:
            job = db.execute("SELECT title,source_url FROM jobs WHERE id=%s", (job_id,)).fetchone()
            if not job:
                raise HTTPException(404)
            docs = db.execute("""SELECT id,kind,body FROM documents
                WHERE job_id=%s ORDER BY created_at,id""", (job_id,)).fetchall()
            segments = db.execute("""SELECT s.start_ms,s.end_ms,s.text FROM segments s
                JOIN documents d ON d.id=s.document_id AND d.user_id=s.user_id
                WHERE d.job_id=%s ORDER BY d.created_at,s.ordinal""", (job_id,)).fetchall()
        return dict(title=job[0], url=job[1], documents=docs, segments=segments)

    @app.post("/api/change")
    def change(body: Operation, request: Request):
        try:
            if body.action == "signout":
                sessions.pop(request.state.token, None)
            elif body.action == "issue":
                if not body.minutes + body.summaries:
                    raise ValueError
                return {"code": admin_local.issue(body.minutes, body.summaries)}
            elif body.action == "purge":
                job = UUID(body.id)
                with connect("web_owner") as db:
                    if not db.execute("""SELECT 1 FROM jobs WHERE id=%s
                            AND state NOT IN ('queued','running') FOR UPDATE""",(job,)).fetchone():
                        raise ValueError
                    if db.execute("""SELECT 1 FROM summary_runs WHERE job_id=%s
                            AND state IN ('queued','running')""",(job,)).fetchone():
                        raise ValueError
                    db.execute("""UPDATE jobs SET deleted_at=coalesce(deleted_at,now()),
                            updated_at=now() WHERE id=%s""",(job,))
                    db.execute("DELETE FROM job_chunks WHERE job_id=%s",(job,))
                    if not db.execute("DELETE FROM documents WHERE job_id=%s RETURNING id",(job,)).fetchone():
                        raise ValueError
            elif body.action == "revoke":
                with connect("web_owner") as db:
                    if not db.execute(
                        "DELETE FROM quota_codes WHERE digest=%s AND redeemed_by IS NULL RETURNING digest",
                        (body.id,),
                    ).fetchone():
                        raise ValueError
            else:
                admin_local.apply(
                    body.action, str(UUID(body.id)), [body.minutes, body.summaries, body.storage]
                )
        except (ValueError, psycopg.IntegrityError):
            raise HTTPException(409, "ineligible operation") from None
        return {"ok": True}

    if dist:
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app


if __name__ == "__main__":
    if not (HOME / "postgres").is_dir():
        raise SystemExit("Start the local website first")
    uvicorn.run(
        build(secret("admin-key.txt"), BASE.parent / "frontend/admin-dist"),
        host="127.0.0.1",
        port=8787,
        proxy_headers=False,
        access_log=False,
    )
