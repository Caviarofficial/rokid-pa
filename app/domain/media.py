"""Bounded, temporary, owner-scoped image storage on configured external drive."""
import base64
import io
import os
from datetime import timedelta, datetime, timezone
from pathlib import Path
from PIL import Image, UnidentifiedImageError
from fastapi import HTTPException
from app.domain import store

MAX_BYTES = 8 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 16_000_000


def root():
    directory = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa")) / "media"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory


def upload(owner, data, *, validate_frame=False):
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "image exceeds 8 MiB")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in {"PNG", "JPEG", "WEBP"}:
                raise HTTPException(415, "PNG, JPEG or WEBP required")
            image.load()
            # Re-encoding strips EXIF and prevents raw file bytes reaching providers.
            frame = image.convert("RGB")
            if validate_frame:
                sample = frame.copy()
                sample.thumbnail((160, 160))
                histogram = sample.convert("L").histogram()
                if sum(histogram[:12]) >= sum(histogram) * 0.995:
                    raise HTTPException(422, "dark_camera_frame")
            output = io.BytesIO()
            frame.save(output, format="JPEG", quality=85)
            sanitized = output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise HTTPException(415, "invalid or oversized image")
    identifier = store.uid()
    path = root() / identifier
    try:
        path.write_bytes(sanitized)
        path.chmod(0o600)
        with store.transaction(owner) as c:
            store.put(c, owner, "media", {"status": "ready", "mime": "image/jpeg",
                "size": len(sanitized), "expires_at": (datetime.now(timezone.utc) +
                timedelta(minutes=15)).isoformat()}, identifier)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {"media_ref": identifier, "expires_in": 900}


def data_url(owner, identifier):
    with store.transaction(owner) as c:
        record = store.get(c, owner, identifier, "media")
        if not record or record["body"]["status"] != "ready":
            raise HTTPException(404, "media not available")
        if datetime.fromisoformat(record["body"]["expires_at"]) <= datetime.now(timezone.utc):
            raise HTTPException(410, "media expired")
        path = root() / record["id"]
        if not path.is_file():
            raise HTTPException(410, "media removed")
        return "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode()


def remove(owner, identifier):
    with store.transaction(owner) as c:
        record = store.get(c, owner, identifier, "media")
        if not record:
            raise HTTPException(404, "media not found")
        (root() / record["id"]).unlink(missing_ok=True)
        store.update(c, record, {"status": "deleted"})
        # Revocation fences late model results even if a provider already saw the image.
        for task in store.listing(c, owner, "run"):
            if task["body"].get("media_ref") == identifier and task["body"]["status"] == "running":
                store.update(c, task, {**task["body"], "status": "cancelled", "error": "media_revoked"})
                for draft in store.listing(c, owner, "draft"):
                    if draft["body"]["run_id"] == task["id"] and draft["body"]["status"] == "pending":
                        store.update(c, draft, {**draft["body"], "status": "superseded"})


def cleanup():
    from sqlalchemy import select
    with store.engine.connect() as c:
        owners = c.execute(select(store.records.c.owner).where(store.records.c.kind == "media").distinct()).scalars().all()
    for owner in owners:
        with store.engine.connect() as c:
            rows = store.listing(c, owner, "media")
        for row in rows:
            body = row["body"]
            if body["status"] == "ready" and datetime.fromisoformat(body["expires_at"]) <= datetime.now(timezone.utc):
                remove(owner, row["id"])
