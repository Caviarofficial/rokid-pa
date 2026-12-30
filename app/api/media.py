import logging

from fastapi import APIRouter, Depends, File, UploadFile, HTTPException, Query
from app.domain import media

logger = logging.getLogger("uvicorn.error")


def router(account):
    routes = APIRouter()

    @routes.post("/v1/media")
    async def upload(file: UploadFile = File(), owner=Depends(account), validate_frame: bool = False,
                     preview_dark_frames: int | None = Query(default=None, ge=0, le=100)):
        # Read at most the bound plus one byte, even when Content-Length is absent.
        data = await file.read(media.MAX_BYTES + 1)
        await file.close()
        try:
            result = media.upload(owner, data, validate_frame=validate_frame)
        except HTTPException as error:
            if validate_frame and preview_dark_frames is not None and error.detail == "dark_camera_frame":
                logger.info("Eye camera first photo dark, dark preview frames=%d", preview_dark_frames)
            raise
        if validate_frame and preview_dark_frames is not None:
            logger.info("Eye camera first photo accepted, dark preview frames=%d", preview_dark_frames)
        return result

    @routes.delete("/v1/media/{identifier}")
    def revoke(identifier: str, owner=Depends(account)):
        media.remove(owner, identifier)
        return {"status": "deleted"}

    @routes.post("/v1/transcribe")
    async def transcribe(file: UploadFile = File(), owner=Depends(account)):
        from app.domain.audio import MAX_BYTES
        from app.adapters.speech import transcribe as recognize
        import httpx
        import asyncio
        data = await file.read(MAX_BYTES + 1)
        await file.close()
        try:
            return await asyncio.to_thread(recognize, data)
        except (ValueError, httpx.HTTPError):
            raise HTTPException(503, "speech_service_unavailable")

    return routes
