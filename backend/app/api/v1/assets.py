"""Tenant-scoped private upload endpoint with media probing before publication."""
import hashlib
import os
import re
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

from fastapi import APIRouter, Cookie, Depends, File, HTTPException, Request, UploadFile

from app.api.v1.auth import COOKIE
from app.core.domain import AssetRef
from app.core.execution import ExecutionContext
from app.core.provider_errors import ProviderError, ProviderErrorCode
from app.services.accounts import AuthRejected
from app.services.storage.local import LocalStorage
from app.services.transcription.ffprobe import probe_media

_ALLOWED = {
    "audio/x-m4a", "audio/x-flac", "audio/mpeg", "audio/mp4", "audio/wav", "audio/x-wav",
    "audio/flac", "audio/ogg", "audio/webm",
    "video/mp4", "video/webm", "video/quicktime", "video/x-matroska",
}
_MAX_BYTES = 500 * 1024 * 1024
_MAX_SECONDS = 7200
_NAME = re.compile(r"[^A-Za-z0-9._ -]+")


def build_assets_router(connect, account_service, storage_root: Path, *, origin: str,
                        ffprobe_executable: str | None = None, limits=None):
    router = APIRouter(prefix="/api/v1/assets", tags=["Assets"])
    maximum=limits.megabytes*1024**2 if limits else _MAX_BYTES
    days=limits.days if limits else 7
    storage = LocalStorage(storage_root, max_bytes=maximum)
    ffprobe_bin = ffprobe_executable or os.environ.get("FFPROBE_PATH", "ffprobe")

    def current_user(token: str | None = Cookie(default=None, alias=COOKIE)):
        if not token:
            raise HTTPException(401, "authentication required")
        try:
            return UUID(account_service.current_user(token)["id"])
        except (AuthRejected, ValueError):
            raise HTTPException(401, "authentication required") from None

    authenticated = Depends(current_user)
    media_file = File(...)

    @router.post("", status_code=201)
    async def upload(request: Request, file: UploadFile = media_file,
                     owner: UUID = authenticated):
        if request.headers.get("origin") != origin:
            raise HTTPException(403, "origin rejected")
        content_type = (file.content_type or "").lower()
        if content_type not in _ALLOWED:
            raise HTTPException(415, "unsupported media type")
        raw_name = Path(file.filename or "upload").name
        filename = _NAME.sub("_", raw_name).strip(" .")[:180] or "upload"
        asset_id = uuid4()
        ref = AssetRef(owner, asset_id)
        upload_ctx = ExecutionContext(owner, uuid4(), uuid4(), float("inf"))
        probe_ctx = ExecutionContext(owner, upload_ctx.job_id, upload_ctx.run_id, monotonic() + 60)
        digest = hashlib.sha256()
        total = 0

        async def chunks():
            nonlocal total
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > maximum:
                    raise HTTPException(413, "file too large")
                digest.update(chunk)
                yield chunk

        try:
            await storage.put(ref, chunks(), upload_ctx)
            media = await probe_media(storage.path_for(ref, upload_ctx), ffprobe_bin, probe_ctx,
                                      max_seconds=limits.seconds if limits else _MAX_SECONDS)
            conn = connect()
            try:
                with conn.transaction():
                    conn.execute("SELECT set_config('app.user_id', %s, true)", (str(owner),))
                    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))
                    used = conn.execute(
                        "SELECT coalesce(sum(size_bytes),0) FROM assets WHERE state!='deleted'"
                    ).fetchone()[0]
                    from app.release.user_limits import limits_for
                    if used + total > limits_for(conn,owner,(0,0,2048))[2] * 1024**2:
                        raise HTTPException(413, "storage quota exceeded")
                    conn.execute(
                        """INSERT INTO assets(id,user_id,storage_key,original_filename,
                             content_type,size_bytes,sha256,duration_ms,format_name,audio_codec,
                             video_codec,width,height,sample_rate,channels,expires_at)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                                   now()+%s*interval '1 day')""",
                        (asset_id, owner, f"{owner}/{asset_id}", filename, content_type,
                         total, digest.hexdigest(), media.duration_ms, media.format_name,
                         media.audio_codec, media.video_codec, media.width, media.height,
                         media.sample_rate, media.channels, days),
                    )
            finally:
                conn.close()
        except ProviderError as exc:
            await storage.delete(ref, upload_ctx)
            status = 503 if exc.code == ProviderErrorCode.MODEL_UNAVAILABLE else 422
            detail = "media probe unavailable" if status == 503 else "invalid or unsupported media"
            raise HTTPException(status, detail) from None
        except BaseException:
            await storage.delete(ref, upload_ctx)
            raise
        finally:
            await file.close()
        return {"id": str(asset_id), "filename": filename, "content_type": content_type,
                "size_bytes": total, "sha256": digest.hexdigest(),
                "duration_ms": media.duration_ms, "format_name": media.format_name,
                "audio_codec": media.audio_codec, "video_codec": media.video_codec,
                "width": media.width, "height": media.height,
                "sample_rate": media.sample_rate, "channels": media.channels,
                "expires_at_days": days}

    return router
