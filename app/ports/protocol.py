"""Versioned device protocol shared by simulated and future physical endpoints."""
from typing import Literal
from pydantic import AliasChoices, BaseModel, Field, ConfigDict


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Capabilities(StrictModel):
    text: bool = True
    camera: bool = Field(default=False, validation_alias=AliasChoices("camera", "photo"))
    rendered_receipt: bool = False
    audio: bool = False


class Registration(StrictModel):
    v: Literal[1] = 1
    device_id: str = Field(min_length=1, max_length=160)
    capabilities: Capabilities = Field(default_factory=Capabilities)


class ActionPayload(StrictModel):
    action: Literal["confirm", "reject", "complete", "snooze", "cancel"]
    draft_id: str | None = None
    reminder_id: str | None = None
    revision: int | None = Field(default=None, ge=1)


class Action(StrictModel):
    v: Literal[1] = 1
    event_id: str = Field(min_length=1, max_length=200)
    payload: ActionPayload


class Receipt(StrictModel):
    v: Literal[1] = 1
    device_id: str = Field(min_length=1, max_length=160)
    message_id: str = Field(min_length=1, max_length=200)
    status: Literal["accepted", "rendered"]


class DeviceInput(StrictModel):
    v: Literal[1] = 1
    event_id: str = Field(min_length=1, max_length=200)
    device_id: str = Field(min_length=1, max_length=160)
    text: str = Field(min_length=1, max_length=8000)
    media_ref: str | None = None
    replay_tools: list[dict] | None = None
