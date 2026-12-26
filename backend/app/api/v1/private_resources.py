"""Authenticated private reads. No filesystem paths are accepted over HTTP."""

import os
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from fastapi.security import APIKeyCookie
from pydantic import BaseModel

from app.api.v1.auth import COOKIE
from app.core.domain import AssetRef
from app.core.execution import ExecutionContext
from app.services.accounts import AuthRejected
from app.services.jobs import JobNotFound


class Document(BaseModel):
    document_id: UUID
    job_id: UUID
    body: str
    language: str | None
    origin: str | None
    model_version: str | None
    created_at: datetime
    updated_at: datetime


class Subtitle(BaseModel):
    ordinal: int
    start_ms: int
    end_ms: int
    text: str
    speaker: str | None


class AssetMetadata(BaseModel):
    asset_id: UUID
    original_filename: str
    content_type: str
    size_bytes: int
    sha256: str
    state: str
    expires_at: datetime | None
    created_at: datetime


class DocumentPage(BaseModel):
    items: list[Document]


class SubtitlePage(BaseModel):
    items: list[Subtitle]


def build_private_router(repository, accounts, storage):
    router = APIRouter(
        prefix="/api/v1",
        tags=["Private resources"],
        responses={
            401: {"description": "Authentication required"},
            404: {"description": "Resource not found"},
        },
    )
    cookie = APIKeyCookie(name=COOKIE, auto_error=False, scheme_name="SessionCookie")

    def owner(token: Annotated[str | None, Depends(cookie)]):
        if not token:
            raise HTTPException(
                401, "authentication required", headers={"Cache-Control": "private, no-store"}
            )
        try:
            return UUID(accounts.current_user(token)["id"])
        except (AuthRejected, ValueError):
            raise HTTPException(
                401, "authentication required", headers={"Cache-Control": "private, no-store"}
            ) from None

    def read(fn, *args):
        try:
            return fn(*args)
        except JobNotFound:
            raise HTTPException(
                404, "resource not found", headers={"Cache-Control": "private, no-store"}
            ) from None

    @router.get("/documents", response_model=DocumentPage)
    def documents(
        response: Response,
        user: Annotated[UUID, Depends(owner)],
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0, le=100000),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": read(repository.documents, user, limit, offset)}

    @router.get("/documents/{document_id}", response_model=Document)
    def document(document_id: UUID, response: Response, user: Annotated[UUID, Depends(owner)]):
        response.headers["Cache-Control"] = "private, no-store"
        return read(repository.document, user, document_id)

    @router.get("/jobs/documents/{document_id}/segments", response_model=SubtitlePage)
    @router.get("/documents/{document_id}/segments", response_model=SubtitlePage)
    def segments(
        document_id: UUID,
        response: Response,
        user: Annotated[UUID, Depends(owner)],
        limit: int = Query(100, ge=1, le=1000),
        after: int = Query(-1, ge=-1),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": read(repository.segments, user, document_id, limit, after)}

    @router.get("/assets/{asset_id}", response_model=AssetMetadata)
    def asset(asset_id: UUID, response: Response, user: Annotated[UUID, Depends(owner)]):
        response.headers["Cache-Control"] = "private, no-store"
        return read(repository.asset, user, asset_id)

    @router.get(
        "/assets/{asset_id}/content",
        response_class=StreamingResponse,
        responses={
            200: {
                "content": {"application/octet-stream": {}},
                "description": "Private full content; Range is not implemented",
            }
        },
    )
    def content(asset_id: UUID, user: Annotated[UUID, Depends(owner)]):
        row = read(repository.asset, user, asset_id)
        ctx = ExecutionContext(user, asset_id, asset_id, float("inf"))
        handle = None
        try:
            handle = storage.open_private(AssetRef(user, asset_id), ctx)
            if os.fstat(handle.fileno()).st_size != row["size_bytes"]:
                raise OSError("size mismatch")
            read(repository.asset, user, asset_id)
        except (OSError, ValueError):
            if handle:
                handle.close()
            raise HTTPException(
                404, "resource not found", headers={"Cache-Control": "private, no-store"}
            ) from None
        except BaseException:
            if handle:
                handle.close()
            raise

        def stream():
            try:
                while block := handle.read(65536):
                    yield block
            finally:
                handle.close()

        from starlette.background import BackgroundTask

        return StreamingResponse(
            stream(),
            media_type="application/octet-stream",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Length": str(row["size_bytes"]),
                "Accept-Ranges": "none",
                "Content-Disposition": f'attachment; filename="{asset_id}"',
            },
            background=BackgroundTask(handle.close),
        )

    return router
