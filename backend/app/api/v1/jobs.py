"""Authenticated task-management HTTP endpoints."""

from datetime import datetime
from typing import Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Cookie,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
)
from pydantic import BaseModel, Field, HttpUrl

from app.api.v1.auth import COOKIE
from app.services.accounts import AuthRejected
from app.services.jobs import JobConflict, JobLimit, JobNotFound
from app.services.summaries import ConsentRequired, Generate, TooLong


class CancelSummary(BaseModel):
    run: str = Field(max_length=64)


class Redemption(BaseModel):
    code: str = Field(min_length=1,max_length=80)


class Heading(BaseModel):
    title: str = Field(max_length=80)


class CreateJob(BaseModel):
    video_link: HttpUrl | None = None
    subtitle_format: Literal["srt","vtt"] | None = None
    summary_title: str = Field(default="",max_length=80)
    auto_local: bool = Field(default=False,strict=True)
    source_type: Literal["text", "url", "upload"] = "url"
    source_url: HttpUrl | None = None
    source_text: str | None = Field(default=None, min_length=1, max_length=100000)
    asset_id: UUID | None = None
    asr_engine: Literal["whisper", "paraformer"] | None = None
    title: str | None = Field(default=None, max_length=300)

    def validate_source(self):
        if self.source_type != "upload" and self.asr_engine is not None:
            raise ValueError("ASR engine is only valid for upload jobs")
        if self.source_type == "url" and (
            self.source_url is None or self.source_text is not None or self.asset_id is not None
        ):
            raise ValueError("url source requires source_url only")
        if self.source_type == "text" and (
            self.source_text is None or self.source_url is not None or self.asset_id is not None
        ):
            raise ValueError("text source requires source_text only")
        if self.source_type == "upload" and (
            self.asset_id is None or self.source_text is not None or self.source_url is not None
        ):
            raise ValueError("upload source requires asset_id only")


def build_jobs_router(repository, account_service, *, origin, results=None, summaries=None):
    router = APIRouter(prefix="/api/v1/jobs", tags=["Jobs"])

    def guard(request: Request):
        if request.headers.get("origin") != origin:
            raise HTTPException(403, "origin rejected")
        if (
            request.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            raise HTTPException(415, "JSON required")

    def user_id(token: str | None = Cookie(default=None, alias=COOKIE)):
        if not token:
            raise HTTPException(401, "authentication required")
        try:
            user = account_service.current_user(token)
            return UUID(user["id"])
        except (AuthRejected, ValueError):
            raise HTTPException(401, "authentication required") from None

    authenticated = Depends(user_id)

    if hasattr(summaries,"automatic"):
        from app.core.local_limiter import LocalLimiter
        limiter = LocalLimiter(10)

        @router.post("/redeem")
        def redeem(request: Request, body: Redemption, owner: UUID = Depends(user_id)):
            import hashlib
            guard(request)
            if not limiter.allow(owner):
                raise HTTPException(429,"too many attempts")
            with repository._db(owner) as db:
                digest=hashlib.sha256(body.code.strip().encode()).hexdigest()
                if not db.execute("SELECT public.redeem_code(%s)",(digest,)).fetchone()[0]:
                    raise HTTPException(409,"code unavailable")
            return {"ok":True}

    @router.post("", status_code=202)
    def create(
        body: CreateJob,
        request: Request,
        response: Response,
        owner=authenticated,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        guard(request)
        if idempotency_key is not None and (
            not idempotency_key.strip() or len(idempotency_key) > 128
        ):
            raise HTTPException(422, "invalid Idempotency-Key")
        try:
            body.validate_source()
            if body.source_type == "url":
                raise HTTPException(422, "URL tasks unavailable")
            if body.source_text is not None and not body.source_text.strip():
                raise HTTPException(422, "empty text")
            options = {}
            if body.subtitle_format:
                from app.services.results import imported
                if body.source_type != "text" or not hasattr(summaries, "automatic"):
                    raise HTTPException(422, "invalid subtitle source")
                imported(body.source_text, "import_" + body.subtitle_format)
                options["subtitle_format"] = body.subtitle_format
            if body.auto_local or body.summary_title:
                model = getattr(summaries,"model",None)
                if not hasattr(summaries,"automatic") or (body.auto_local and not (model and model.local)):
                    raise HTTPException(409,"local automation unavailable")
                options["organization"]=(body.summary_title.strip(),model.policy if body.auto_local else None)
            value = repository.create(
                owner,
                body.source_type,
                str(body.video_link) if body.video_link and body.video_link.scheme=="https" and not body.video_link.username and not body.video_link.password else None,
                body.source_text,
                body.title,
                idempotency_key,
                body.asset_id,
                body.asr_engine,
                **options,
            )
            response.headers["Cache-Control"] = "no-store"
            return value
        except JobLimit:
            raise HTTPException(429, "active job limit") from None
        except JobNotFound:
            raise HTTPException(404, "asset unavailable") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except JobConflict:
            raise HTTPException(409, "idempotency conflict") from None

    @router.get("")
    def list_jobs(
        owner=authenticated,
        limit: int = Query(20, ge=1, le=100),
        before: datetime | None = None,
        before_id: UUID | None = None,
    ):
        if before_id and not before:
            raise HTTPException(422, "missing cursor timestamp")
        return {"items": repository.list(owner, limit, before, before_id)}

    @router.get("/quota")
    def quota(owner=authenticated):
        return repository.quota(owner)

    @router.post("/{job_id}/retry", status_code=202)
    def retry(job_id: UUID, request: Request, owner=authenticated):
        guard(request)
        try:
            return repository.retry(owner, job_id)
        except JobNotFound:
            raise HTTPException(404, "job or asset unavailable") from None
        except JobLimit:
            raise HTTPException(429, "active job limit") from None
        except JobConflict:
            raise HTTPException(409, "cannot retry") from None

    @router.get("/{job_id}")
    def get_job(job_id: UUID, owner=authenticated):
        try:
            return repository.get(owner, job_id)
        except JobNotFound:
            raise HTTPException(404, "job not found") from None

    @router.post("/{job_id}/cancel")
    def cancel_job(job_id: UUID, request: Request, owner=authenticated):
        guard(request)
        try:
            return repository.cancel(owner, job_id)
        except JobNotFound:
            raise HTTPException(404, "job not found") from None
        except JobConflict:
            raise HTTPException(409, "job cannot be cancelled") from None

    @router.delete("/{job_id}", status_code=204)
    def delete_job(job_id: UUID, request: Request, owner=authenticated):
        guard(request)
        try:
            repository.soft_delete(owner, job_id)
            return Response(status_code=204)
        except JobNotFound:
            raise HTTPException(404, "job not found") from None
        except JobConflict:
            raise HTTPException(409, "cancel or finish the job before deletion") from None

    if results is None or summaries is None:
        return router

    def call(fn, *args):
        try:
            return fn(*args)
        except JobNotFound:
            raise HTTPException(404, "result unavailable") from None
        except JobConflict:
            raise HTTPException(409, "version changed") from None
        except ConsentRequired:
            raise HTTPException(403, "consent required") from None
        except TooLong:
            raise HTTPException(413, "summary too long") from None
        except JobLimit:
            raise HTTPException(429, "summary budget") from None
        except ValueError:
            raise HTTPException(422, "invalid result") from None

    @router.get("/{job_id}/result")
    def result(job_id: UUID, owner=authenticated):
        return call(results.read, owner, job_id)

    @router.get("/batch/export")
    def batch(ids: str, fmt: str, owner=authenticated):
        from io import BytesIO
        from zipfile import ZIP_DEFLATED, ZipFile

        try:
            jobs = [UUID(value) for value in ids.split(",")]
        except ValueError:
            raise HTTPException(422, "invalid jobs") from None
        if not 1 <= len(jobs) <= 20 or len(set(jobs)) != len(jobs):
            raise HTTPException(422, "invalid batch")
        formats = list(dict.fromkeys(fmt.split(",")))
        if set(formats) - {"txt","md","srt","summary","sentences","article"}:
            raise HTTPException(422, "invalid format")
        from app.services.results import filename
        import re
        buf = BytesIO()
        size = 0
        with ZipFile(buf, "w", ZIP_DEFLATED) as archive:
            for index, job in enumerate(jobs, 1):
                for kind in formats:
                    if kind in {"sentences", "article"}:
                        content = call(summaries.status, owner, job)["content"]
                        if not content or not content.corrected:
                            raise HTTPException(409, "correction unavailable")
                        text = re.sub(r"([a-zA-Z])\s*\n\s*(?=[a-zA-Z])",r"\1 ",content.corrected)
                        text = re.sub(r"\s*\n\s*", "", text)
                        body = re.sub(r"([。！？!?]+[”’」』]?|\.(?=\s|$))\s*",r"\1\n",text).strip()
                        if kind == "article":
                            lines = body.splitlines()
                            body = "\n\n".join("　　"+"".join(lines[i:i+5]) for i in range(0,len(lines),5))
                        name = filename(call(repository.get, owner, job)["title"] or "任务",
                                        "矫正句子.txt" if kind=="sentences" else "矫正文章.txt")
                    else:
                        name, body = (call(summaries.export, owner, job) if kind == "summary"
                                      else call(results.export, owner, job, kind))
                    data = body.encode("utf8") if isinstance(body, str) else body
                    size += len(data)
                    if size > 32 * 1024 * 1024:
                        raise HTTPException(413, "batch too large")
                    archive.writestr(f"{index:02d}-" + name.replace("/", "_").replace(chr(92), "_"), data)
        return Response(buf.getvalue(), media_type="application/x-lcs-bytes", headers={
            "Cache-Control": "private, no-store",
        })

    @router.get("/{job_id}/download/{fmt}")
    def download(job_id: UUID, fmt: Literal["txt", "md", "srt", "summary"], owner=authenticated):
        if fmt == "summary":
            name, body = call(summaries.export, owner, job_id)
        else:
            name, body = call(results.export, owner, job_id, fmt)
        extension = name.rsplit(".", 1)[-1]
        return Response(
            body,
            media_type="text/plain",
            headers={
                "Content-Disposition": f"""attachment; filename="LocalClipScribe.{extension}"; filename*=UTF-8''{quote(name, safe="")}""",
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.post("/{job_id}/heading")
    def heading(job_id: UUID, body: Heading, request: Request, owner=authenticated):
        guard(request)
        if not hasattr(summaries,"rename"):
            raise HTTPException(404)
        return call(summaries.rename,owner,job_id,body.title.strip())

    @router.get("/{job_id}/summary")
    def summary(job_id: UUID, owner=authenticated):
        return call(summaries.status, owner, job_id)

    @router.post("/{job_id}/summary", status_code=202)
    def generate(
        job_id: UUID, body: Generate, request: Request, tasks: BackgroundTasks, owner=authenticated
    ):
        guard(request)
        run = call(summaries.start, owner, job_id, body)
        if getattr(summaries,"durable",False):
            return {"state":"queued","run":run.stamp}
        tasks.add_task(summaries.generate, run)
        return {"state": "running", "run": run.stamp}

    @router.post("/{job_id}/summary/cancel")
    def cancel_summary(job_id: UUID, body: CancelSummary, request: Request, owner=authenticated):
        guard(request)
        return call(summaries.cancel, owner, job_id, body.run)

    return router
