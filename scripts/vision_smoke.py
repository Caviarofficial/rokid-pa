"""Probe configured model's actual visual capability with a synthetic image."""
import io
import json
import time
from pathlib import Path
from PIL import Image, ImageDraw
from app.domain import store, media
from app.harness.runner import provider

store.initialize()
image = Image.new("RGB", (360, 120), "white")
ImageDraw.Draw(image).text((20, 35), "PA TEST 42", fill="black", font_size=36)
output = io.BytesIO()
image.save(output, format="PNG")
owner = "vision-probe-" + store.uid()
identifier = media.upload(owner, output.getvalue())["media_ref"]
started = time.monotonic()
try:
    result = provider([{"role": "user", "content": [
        {"type": "text", "text": "Read the letters and number in this image. Reply with the text only."},
        {"type": "image_url", "image_url": {"url": media.data_url(owner, identifier)}}]}])
    reply = result["choices"][0]["message"].get("content", "")
    report = {"status": "passed" if "42" in reply else "failed", "reply": reply,
              "elapsed_ms": round((time.monotonic()-started)*1000)}
except Exception as error:
    report = {"status": "unsupported_or_failed", "error_type": type(error).__name__}
finally:
    media.remove(owner, identifier)
Path("reports").mkdir(exist_ok=True)
Path("reports/vision-smoke.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report, ensure_ascii=False))
