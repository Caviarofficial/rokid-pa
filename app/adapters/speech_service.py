"""Private recognition service for deployments without the Langflow runtime."""
import asyncio
from pathlib import Path
import os
import secrets

from fastapi import FastAPI, Header, HTTPException, Request

from app.adapters.local_speech import recognize
from app.domain.audio import MAX_BYTES

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
key = (Path(os.environ["PA_STORAGE_ROOT"]) / "keys/runtime.key").read_text()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/transcribe")
async def transcribe(request: Request, x_runtime_key: str = Header(default="")):
    if not secrets.compare_digest(x_runtime_key.encode(), key.encode()):
        raise HTTPException(401, "invalid speech service key")
    data = bytearray()
    async for chunk in request.stream():
        if len(chunk) > MAX_BYTES - len(data):
            raise HTTPException(413, "audio exceeds the upload limit")
        data.extend(chunk)
    try:
        return await asyncio.to_thread(recognize, bytes(data))
    except ValueError:
        raise HTTPException(422, "invalid WAV audio")
    except (OSError, ImportError):
        raise HTTPException(503, "speech model unavailable")
