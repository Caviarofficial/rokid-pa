"""Encrypted task tickets through an imported visual flow or private runtime."""
import json
import os
from pathlib import Path
import httpx
from app.domain import invocations


def invoke(owner, run_id, system, messages):
    storage = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
    ticket = invocations.create(owner, run_id, {
        "owner": owner, "run_id": run_id, "system": system, "messages": messages})
    with httpx.Client(timeout=110) as client:
        response = None
        if os.getenv("PA_LANGFLOW_TRANSPORT", "direct") == "flow":
            config_path = storage / "keys/langflow-flow.json"
            if not config_path.exists():
                raise ValueError("langflow_flow_not_provisioned")
            config = json.loads(config_path.read_text())
            try:
                response = client.post("http://127.0.0.1:7860/api/v1/run/" + config["flow_id"],
                    headers={"x-api-key": config["api_key"]},
                    json={"input_value": json.dumps({"ticket": ticket}),
                          "input_type": "chat", "output_type": "chat", "session_id": run_id})
            except httpx.ConnectError:
                # A failed connection cannot have delivered the ticket to the flow.
                # Read and write errors may follow acceptance, so they propagate.
                pass
        if response is None:
            keyfile = storage / "keys/runtime.key"
            if not keyfile.exists():
                raise ValueError("langflow_runtime_not_started")
            response = client.post("http://127.0.0.1:8788/invoke-ticket",
                headers={"X-Runtime-Key": keyfile.read_text()}, json={"ticket": ticket})
        response.raise_for_status()
    return invocations.result(owner, ticket)
