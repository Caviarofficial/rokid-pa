import os
from pathlib import Path
import httpx
from app.domain.audio import validate


def transcribe(data):
    validate(data)
    root = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
    keyfile = root / "keys/runtime.key"
    if not keyfile.exists():
        raise ValueError("speech_runtime_unavailable")
    with httpx.Client(timeout=60) as client:
        base_url = os.getenv("PA_SPEECH_RUNTIME_URL", "http://127.0.0.1:8788")
        response = client.post(base_url + "/transcribe",
            headers={"X-Runtime-Key": keyfile.read_text(), "Content-Type": "audio/wav"}, content=data)
        response.raise_for_status()
        return response.json()
