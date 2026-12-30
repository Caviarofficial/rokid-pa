"""Import the visual graph and keep its API credentials in external private storage."""
import json
import os
from pathlib import Path
import httpx

storage = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
login = json.loads((storage / "keys/langflow-login.json").read_text())
private_path = storage / "keys/langflow-flow.json"
graph = json.loads(Path("flows/personal-agent.langflow.json").read_text())
with httpx.Client(base_url="http://127.0.0.1:7860", timeout=30) as client:
    response = client.post("/api/v1/login", data=login)
    response.raise_for_status()
    client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
    if private_path.exists():
        config = json.loads(private_path.read_text())
        response = client.patch("/api/v1/flows/" + config["flow_id"], json=graph)
    else:
        response = client.post("/api/v1/flows/", json=graph)
    response.raise_for_status()
    flow_id = response.json()["id"]
    if not private_path.exists():
        key_response = client.post("/api/v1/api_key/", json={"name": "personal-agent-server"})
        key_response.raise_for_status()
        result = key_response.json()
        key = result.get("api_key")
        if not isinstance(key, str):
            raise RuntimeError("API key response schema differs")
        config = {"flow_id": flow_id, "api_key": key}
        private_path.write_text(json.dumps(config))
        private_path.chmod(0o600)
    print("Visual flow imported:", flow_id)
