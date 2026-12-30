from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ConfigDict
from app.domain import store, preferences


class PreferencesPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proactive_enabled: bool | None = Field(default=None, strict=True)
    all_paused: bool | None = Field(default=None, strict=True)
    wear_briefing_enabled: bool | None = Field(default=None, strict=True)
    offline_reminders_enabled: bool | None = Field(default=None, strict=True)
    quiet_start: int | None = Field(default=None, ge=0, le=23)
    quiet_end: int | None = Field(default=None, ge=0, le=23)
    quiet_start_minute: int | None = Field(default=None, ge=0, le=59)
    quiet_end_minute: int | None = Field(default=None, ge=0, le=59)
    timezone: str | None = None
    daily_limit: int | None = Field(default=None, ge=0, le=2)


def router(account):
    routes = APIRouter()

    @routes.get("/v1/preferences")
    def get(owner=Depends(account)):
        with store.engine.connect() as c:
            return preferences.read(c, owner)

    @routes.patch("/v1/preferences")
    def patch(body: PreferencesPatch, owner=Depends(account)):
        values = body.model_dump(exclude_none=True)
        if "timezone" in values:
            try:
                ZoneInfo(values["timezone"])
            except (ZoneInfoNotFoundError, ValueError):
                raise HTTPException(422, "invalid timezone")
        with store.transaction(owner) as c:
            result = preferences.save(c, owner, values)
            store.emit(c, owner, {"type": "preferences.changed", "payload": result})
        return result
    return routes
