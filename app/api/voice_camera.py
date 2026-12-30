"""Hand off an explicit AIUI inspection to one configured capture client."""
import os
from secrets import compare_digest
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.aiui import digest
from app.domain import media, store


class Inspection(BaseModel):
    request_id: UUID


class Failure(BaseModel):
    claim: str = Field(min_length=32, max_length=32)
    reason: str = Field(pattern=r"^(unavailable|uncertain_frame|no_frame)$")


def router(account):
    routes = APIRouter()

    def native_enabled():
        return os.getenv("PA_NATIVE_INSPECTION_ROUTE") == "1"

    def target(owner):
        if not os.getenv("PA_VOICE_CAMERA_OWNER") or owner != os.getenv("PA_VOICE_CAMERA_OWNER"):
            raise HTTPException(404, "voice_camera_disabled")
        return owner + "-phone"

    def window(authorization: str = Header(default=""), owner=Depends(account)):
        token = authorization.split()[-1]
        if not token.startswith("rpa_"):
            raise HTTPException(403)
        return owner, digest(token)

    def phone(authorization: str = Header(default=""),
              device: str = Header(default="", alias="X-PA-Device"), owner=Depends(account)):
        if authorization.split()[-1].startswith("rpa_") or target(owner) != device:
            raise HTTPException(403)
        return owner

    def glasses(authorization: str = Header(default="")):
        owner = os.getenv("PA_VOICE_CAMERA_OWNER")
        key = os.getenv("PA_NATIVE_INSPECTION_KEY", "")
        if not owner or not key or not compare_digest(authorization.encode(), ("Bearer " + key).encode()):
            raise HTTPException(401)
        until = os.getenv("PA_NATIVE_INSPECTION_UNTIL")
        if not until or datetime.fromisoformat(until) <= datetime.now(timezone.utc):
            raise HTTPException(401)
        return owner

    def record(db, owner, identifier=None):
        row = store.get(db, owner, owner + ":voice-camera", "voice_camera")
        if identifier is not None and (not row or row["body"]["request_id"] != identifier.hex):
            raise HTTPException(404)
        return row

    def expired(body):
        return datetime.fromisoformat(body["expires_at"]) <= datetime.now(timezone.utc)

    def result(body):
        if expired(body) and body["status"] in {"queued", "capturing"}:
            return {"status": "failed", "reason": "timeout"}
        return {key: body[key] for key in ("status", "media_ref", "reason") if key in body}

    @routes.post("/v1/aiui/inspection")
    def start(body: Inspection, response: Response, session=Depends(window)):
        owner, origin = session
        device = target(owner)
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
        response.headers["Cache-Control"] = "no-store"
        with store.transaction(owner) as db:
            row = record(db, owner)
            if row:
                previous = row["body"]
                if previous["request_id"] == body.request_id.hex and previous["origin"] == origin:
                    return result(previous)
                if previous["status"] in {"queued", "capturing"} and not expired(previous):
                    raise HTTPException(409, "inspection_in_progress")
            source = "glasses" if native_enabled() else "phone"
            if source == "glasses":
                heartbeat = store.get(db, owner, owner + ":native-camera-online", "native_camera_online")
                if not heartbeat or expired(heartbeat["body"]):
                    raise HTTPException(503, "native_camera_offline")
            data = {"status": "queued", "origin": origin, "request_id": body.request_id.hex,
                    "expires_at": expires_at, "source": source}
            if row:
                store.update(db, row, data)
            else:
                store.put(db, owner, "voice_camera", data, owner + ":voice-camera")
            if source == "phone":
                store.emit(db, owner, {"type": "mobile.inspection", "payload": {
                    "request_id": body.request_id.hex, "device_id": device}})
            return result(data)

    @routes.get("/v1/aiui/inspection/{identifier}")
    def status(identifier: UUID, response: Response, session=Depends(window)):
        owner, origin = session
        with store.engine.connect() as db:
            row = record(db, owner, identifier)
        if row["body"]["origin"] != origin:
            raise HTTPException(404)
        response.headers["Cache-Control"] = "no-store"
        return result(row["body"])

    @routes.post("/v1/mobile/inspection/{identifier}/claim")
    def claim(identifier: UUID, owner=Depends(phone)):
        with store.transaction(owner) as db:
            row = record(db, owner, identifier)
            body = row["body"]
            if body["status"] != "queued" or body.get("source", "phone") != "phone" or expired(body):
                raise HTTPException(409)
            lease = store.uid()
            store.update(db, row, {**body, "status": "capturing", "claim": lease})
        return {"claim": lease}

    @routes.post("/v1/mobile/inspection/ready")
    def phone_relay_ready(owner=Depends(phone)):
        key = owner + ":phone-camera-relay"
        presence = {"expires_at": (datetime.now(timezone.utc) + timedelta(seconds=25)).isoformat()}
        with store.transaction(owner) as db:
            previous = store.get(db, owner, key, "phone_camera_relay")
            if previous:
                store.update(db, previous, presence)
            else:
                store.put(db, owner, "phone_camera_relay", presence, key)
        return {"status": "ready"}

    @routes.post("/v1/glasses/inspection/poll")
    def poll(owner=Depends(glasses)):
        key = owner + ":native-camera-online"
        now = datetime.now(timezone.utc)
        presence = {"expires_at": (now + timedelta(seconds=12)).isoformat()}
        with store.transaction(owner) as db:
            heartbeat = store.get(db, owner, key, "native_camera_online")
            if heartbeat:
                store.update(db, heartbeat, presence)
            else:
                store.put(db, owner, "native_camera_online", presence, key)
            row = record(db, owner)
            body = row["body"] if row else None
            if not body or body["status"] != "queued" or body.get("source") != "glasses" or expired(body):
                return {"status": "idle"}
            lease = store.uid()
            store.update(db, row, {**body, "status": "capturing", "claim": lease})
            return {"status": "capturing", "id": body["request_id"], "claim": lease}

    def capturing(db, owner, identifier, lease):
        row = record(db, owner, identifier)
        body = row["body"]
        if body["status"] != "capturing" or body.get("claim") != lease or expired(body):
            raise HTTPException(409)
        return row

    @routes.post("/v1/mobile/inspection/{identifier}/failure")
    def fail(identifier: UUID, failure: Failure, owner=Depends(phone)):
        return save_failure(identifier, failure, owner)

    @routes.post("/v1/glasses/inspection/{identifier}/failure")
    def glasses_fail(identifier: UUID, failure: Failure, owner=Depends(glasses)):
        return save_failure(identifier, failure, owner, source="glasses")

    def save_failure(identifier, failure, owner, source="phone"):
        with store.transaction(owner) as db:
            row = capturing(db, owner, identifier, failure.claim)
            if row["body"].get("source", "phone") != source:
                raise HTTPException(403)
            store.update(db, row, {**row["body"], "status": "failed", "reason": failure.reason})
        return {"status": "failed"}

    @routes.put("/v1/mobile/inspection/{identifier}/frame")
    async def frame(identifier: UUID, request: Request,
                    lease: str = Header(alias="X-PA-Capture-Claim"), owner=Depends(phone)):
        return await read_frame(identifier, request, lease, owner)

    @routes.put("/v1/glasses/inspection/{identifier}/frame")
    async def glasses_frame(identifier: UUID, request: Request,
                            lease: str = Header(alias="X-PA-Capture-Claim"), owner=Depends(glasses)):
        return await read_frame(identifier, request, lease, owner, source="glasses")

    async def read_frame(identifier, request, lease, owner, source="phone"):
        with store.engine.connect() as db:
            row = capturing(db, owner, identifier, lease)
            if row["body"].get("source", "phone") != source:
                raise HTTPException(403)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > media.MAX_BYTES:
                raise HTTPException(413)
            raw.extend(chunk)
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(store_frame, owner, identifier, lease, raw)

    def store_frame(owner, identifier, lease, raw):
        # media.upload has its own owner transaction. Recheck the claim before publishing its reference.
        reference = None
        try:
            reference = media.upload(owner, raw, validate_frame=True)["media_ref"]
            outcome = {"status": "ready", "media_ref": reference}
        except HTTPException as error:
            reason = "dark_camera_frame" if error.detail == "dark_camera_frame" else "no_frame"
            outcome = {"status": "failed", "reason": reason}
        try:
            with store.transaction(owner) as db:
                row = capturing(db, owner, identifier, lease)
                store.update(db, row, {**row["body"], **outcome})
        except Exception:
            if reference:
                media.remove(owner, reference)
            raise
        return {"status": outcome["status"]}

    return routes
