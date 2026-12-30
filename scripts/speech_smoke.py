"""API-level local ASR check using a public-domain speech excerpt."""
from pathlib import Path
import json
import time
import httpx

source = Path("/mnt/pa-data/rokid-pa/tmp/jfk.wav")
if not source.exists():
    raise SystemExit("Prepare the external JFK WAV fixture first; see docs/运行手册.md")
started = time.monotonic()
with source.open("rb") as audio:
    response = httpx.post("http://127.0.0.1:8787/v1/transcribe",
        headers={"Authorization": "Bearer demo-alice-local"},
        files={"file": ("sample.wav", audio, "audio/wav")}, timeout=90)
report = {"http_status": response.status_code, "elapsed_seconds": round(time.monotonic()-started, 2),
          "result": response.json(), "fixture_source": "https://github.com/openai/whisper/blob/main/tests/jfk.flac"}
Path("reports/speech-smoke.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report, ensure_ascii=False))
assert response.is_success
assert "country" in report["result"]["text"].lower()
