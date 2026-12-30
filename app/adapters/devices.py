"""Browser queue and Rokid cloud implementations of the same output contract."""
import httpx
from sqlalchemy import select
from app.domain import store
from app.ports.device import DeviceOutput, DeliveryResult


class BrowserChannel:
    def send(self, owner, output: DeviceOutput):
        with store.transaction(owner) as connection:
            existing = connection.execute(select(store.outbox).where(
                store.outbox.c.owner == owner, store.outbox.c.message_id == output.message_id)).mappings().first()
            body = output.model_dump(mode="json", exclude={"message_id", "at"}, exclude_none=True)
            if existing:
                if any(existing["body"].get(key) != value for key, value in body.items()):
                    raise ValueError("message_id reused with different output")
            else:
                store.emit(connection, owner, body, output.message_id)
        return DeliveryResult(channel="browser", message_id=output.message_id, status="queued")


class RokidChannel:
    def __init__(self, key, bindings, client=None):
        self.key = key
        self.bindings = bindings
        self.client = client

    def send(self, owner, output: DeviceOutput):
        binding = self.bindings.get(owner)
        if not binding or not self.key:
            raise ValueError("trusted Rokid account binding and credential required")
        lines = output.payload.get("lines", [])
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            raise ValueError("lines must be a list of strings")
        message = {"agent_id": binding["agent_id"], "content": "\n".join(lines[:3])}
        if output.type == "output.confirm" or output.payload.get("actions"):
            message["tool"] = {"name": binding["page"],
                "parameters": {"type": "object", "properties": {
                    "message_id": output.message_id,
                    **{key: output.payload[key] for key in ("draft_id", "reminder_id", "revision")
                       if key in output.payload}}}}
        body = {"message_id": output.message_id, "account_id": binding["account_id"], "message": message}
        client = self.client or httpx.Client(timeout=10)
        try:
            response = client.post("https://rcs.rokid.com/metis/callback/message",
                headers={"Authorization": "Bearer " + self.key}, json=body)
            if response.status_code == 429 or response.status_code >= 500:
                return DeliveryResult(channel="rokid", message_id=output.message_id, status="unknown")
            response.raise_for_status()
            try:
                result = response.json()
            except ValueError:
                return DeliveryResult(channel="rokid", message_id=output.message_id, status="unknown")
            accepted = (isinstance(result, dict) and type(result.get("code")) is int and
                        result["code"] == 1 and isinstance(result.get("data"), dict) and
                        result["data"].get("success") is True)
            return DeliveryResult(channel="rokid", message_id=output.message_id,
                status="accepted" if accepted else "failed", provider_ref=result.get("uuid") if isinstance(result, dict) else None)
        except (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout):
            return DeliveryResult(channel="rokid", message_id=output.message_id, status="retryable")
        except httpx.TransportError:
            return DeliveryResult(channel="rokid", message_id=output.message_id, status="unknown")
        except (httpx.HTTPStatusError, ValueError, TypeError):
            return DeliveryResult(channel="rokid", message_id=output.message_id, status="failed")
        finally:
            if self.client is None:
                client.close()
