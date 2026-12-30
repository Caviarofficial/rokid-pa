"""Device boundary: accepted by a channel never means rendered or handled."""
from typing import Literal, Protocol
from datetime import datetime
from pydantic import BaseModel, Field, ConfigDict


class DeviceOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    v: Literal[1] = 1
    message_id: str
    type: Literal["output.answer", "output.confirm", "output.reminder", "notification.saved"]
    run_id: str | None = None
    at: datetime | None = None
    payload: dict


class DeliveryResult(BaseModel):
    channel: str
    message_id: str
    status: Literal["queued", "accepted", "retryable", "unknown", "failed"]
    provider_ref: str | None = None


class DeviceChannel(Protocol):
    def send(self, owner: str, output: DeviceOutput) -> DeliveryResult: ...
