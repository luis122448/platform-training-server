"""media-api: video catalog, streaming upload and signed HLS URLs.

    uvicorn app.main:app --host 0.0.0.0 --port 8000

Every route lives under API_PREFIX (default /media-api): the gateway forwards the public path
unchanged, so no URL rewrite or root_path is involved.
"""
import json
import logging
import shutil
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import delete, insert, select, text

from app.config import settings
from app.db import READY, UPLOADED, engine, videos
from app.security import CurrentUser, admin_user, current_user
from app.signing import signed_url
from app.uploads import stream_upload

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("media-api")

P = settings.api_prefix


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    settings.originals_dir.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(
    lifespan=lifespan,
    title="Platform Training · Media API",
    version="1.1.0",
    description="Video upload, ffmpeg HLS transcoding and signed streaming.",
    docs_url=f"{P}/docs",
    redoc_url=None,
    openapi_url=f"{P}/openapi.json",
)
router = APIRouter(prefix=P)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def to_dto(row, admin: bool = False) -> dict:
    ready = row.status == READY
    try:
        renditions = json.loads(row.renditions) if row.renditions else []
    except ValueError:
        renditions = []
    dto = {
        "id": str(row.id_video),
        "title": row.title,
        "description": row.description,
        "status": row.status,
        "durationSeconds": float(row.duration_seconds) if row.duration_seconds is not None else None,
        "width": row.width,
        "height": row.height,
        "renditions": renditions,
        "thumbnailUrl": signed_url(row.id_video, "thumbnail.jpg") if ready else None,
        "hlsUrl": signed_url(row.id_video, "master.m3u8") if ready else None,
        "credit": row.credit,
        "sourceUrl": row.source_url,
        "createdAt": _iso(row.create_at),
    }
    if admin:
        dto.update({
            "error": row.error,
            "originalFilename": row.original_filename,
            "sizeBytes": row.size_bytes,
            "attempts": row.attempts,
            "processingStartedAt": _iso(row.processing_started_at),
            "processingFinishedAt": _iso(row.processing_finished_at),
        })
    return dto


@router.get("/health", tags=["health"])
def health():
    return {"status": "UP"}


@router.get("/health/ready", tags=["health"])
def ready():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"status": "DOWN", "db": str(exc)[:200]}, status_code=503)
    if not settings.media_dir.is_dir():
        return JSONResponse({"status": "DOWN", "storage": "missing"}, status_code=503)
    return {"status": "UP"}


@router.get("/videos", tags=["videos"])
def list_videos(all: bool = False, user: CurrentUser = Depends(current_user)):  # noqa: A002
    show_all = all and user.is_admin
    query = select(videos).order_by(videos.c.create_at.desc())
    if not show_all:
        query = query.where(videos.c.status == READY)
    with engine.connect() as conn:
        rows = conn.execute(query).all()
    return [to_dto(r, admin=user.is_admin) for r in rows]


@router.get("/videos/{video_id}", tags=["videos"])
def get_video(video_id: UUID, user: CurrentUser = Depends(current_user)):
    with engine.connect() as conn:
        row = conn.execute(select(videos).where(videos.c.id_video == video_id)).first()
    if row is None or (row.status != READY and not user.is_admin):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Video not found")
    return to_dto(row, admin=user.is_admin)


@router.post("/videos", status_code=status.HTTP_202_ACCEPTED, tags=["videos"],
             openapi_extra={"requestBody": {"content": {"multipart/form-data": {"schema": {
                 "type": "object", "required": ["file", "title"],
                 "properties": {
                     "file": {"type": "string", "format": "binary"},
                     "title": {"type": "string"},
                     "description": {"type": "string"},
                     "credit": {"type": "string"},
                     "sourceUrl": {"type": "string"},
                 }}}}}})
async def upload_video(request: Request, user: CurrentUser = Depends(admin_user)):
    video_id = uuid.uuid4()
    final = settings.originals_dir / str(video_id)
    part = settings.originals_dir / f"{video_id}.part"
    result = await stream_upload(request, part, settings.max_upload_bytes)
    title = (result.fields.get("title") or "").strip()
    if not title:
        part.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="title is required")
    part.rename(final)

    def field(name: str, limit: int) -> str | None:
        value = (result.fields.get(name) or "").strip()
        return value[:limit] or None

    with engine.begin() as conn:
        conn.execute(insert(videos).values(
            id_video=video_id,
            title=title[:200],
            description=field("description", 2000),
            credit=field("credit", 1000),
            source_url=field("sourceUrl", 1000) or field("source_url", 1000),
            status=UPLOADED,
            original_filename=result.filename,
            size_bytes=result.size_bytes,
            create_by=user.id_user,
            update_by=user.id_user,
        ))
    log.info("upload %s '%s' %s (%d bytes) by %s", video_id, title, result.filename, result.size_bytes,
             user.username)
    # The row is UPLOADED until the worker claims it (seconds); the contract reports the pipeline state.
    return {"id": str(video_id), "status": "PROCESSING"}


@router.delete("/videos/{video_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["videos"])
def delete_video(video_id: UUID, user: CurrentUser = Depends(admin_user)):
    with engine.begin() as conn:
        deleted = conn.execute(delete(videos).where(videos.c.id_video == video_id)).rowcount
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Video not found")
    shutil.rmtree(settings.media_dir / str(video_id), ignore_errors=True)
    (settings.originals_dir / str(video_id)).unlink(missing_ok=True)
    log.info("deleted %s by %s", video_id, user.username)


app.include_router(router)
