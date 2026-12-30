"""Visual Langflow component delegating to the private, account-scoped native runtime."""
import json
import os
from pathlib import Path
import httpx
from lfx.custom import Component
from lfx.io import MessageTextInput, Output
from lfx.schema import Message


class PersonalAgentComponent(Component):
    display_name = "Personal Agent Harness"
    description = "Authenticated server input → native AgentComponent tools → structured result"
    icon = "Bot"
    name = "PersonalAgentHarness"
    inputs = [MessageTextInput(name="input_value", display_name="Trusted task envelope", required=True)]
    outputs = [Output(display_name="Agent result", name="response", method="respond")]

    def respond(self) -> Message:
        payload = json.loads(self.input_value)
        root = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
        key = (root / "keys/runtime.key").read_text()
        with httpx.Client(timeout=95) as client:
            result = client.post("http://127.0.0.1:8788/invoke-ticket",
                headers={"X-Runtime-Key": key}, json=payload)
            result.raise_for_status()
        return Message(text=json.dumps(result.json(), ensure_ascii=False))
