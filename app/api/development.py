import os
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from app.domain import store, faults


class FaultSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_unavailable: bool = False
    drop_receipts: bool = False
    withhold_outbox: bool = False
    tool_rate_limited: bool = False
    tool_timeout: bool = False


class ClockSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    now: str | None = None

def router(account):
    routes = APIRouter()

    @routes.post("/v1/dev/faults")
    def configure(body: FaultSettings, owner=Depends(account)):
        if os.getenv("PA_PROFILE", "replay") != "replay":
            raise HTTPException(404)
        with store.transaction(owner) as connection:
            return faults.save(connection, owner, body.model_dump())
    @routes.post("/v1/dev/clock")
    def clock(body: ClockSettings, owner=Depends(account)):
        if os.getenv("PA_PROFILE", "replay") != "replay":
            raise HTTPException(404)
        if body.now:
            try:
                value = datetime.fromisoformat(body.now)
                if value.tzinfo is None:
                    raise ValueError()
            except ValueError:
                raise HTTPException(422, "clock requires an ISO datetime with timezone")
        from app.domain.clock import set_time
        with store.transaction(owner) as connection:
            return set_time(connection, owner, body.now)

    return routes
