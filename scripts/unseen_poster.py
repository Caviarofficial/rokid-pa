"""One external poster selected after prompt freeze; extract only event metadata."""
import hashlib
import json
from pathlib import Path
import httpx
from sqlalchemy import select
from fastapi.testclient import TestClient
from app.api.main import app, account
from app.domain import store, media

page = "https://www.pcs.tsinghua.edu.cn/info/1032/2221.htm"
url = "https://www.pcs.tsinghua.edu.cn/__local/F/52/61/579E7D1A3853B2EA380CF32E592_DC87FBBC_A4324.jpg"
owner = "unseen-poster-" + store.uid()
response = httpx.get(url, timeout=15)
response.raise_for_status()
assert len(response.content) < media.MAX_BYTES
digest = hashlib.sha256(response.content).hexdigest()
store.initialize()
reference = media.upload(owner, response.content)["media_ref"]
app.dependency_overrides[account] = lambda: owner
try:
    with TestClient(app) as client:
        client.post("/v1/devices/register", json={"device_id": owner}).raise_for_status()
        result = client.post("/v1/inputs", json={"event_id": store.uid(), "device_id": owner, "media_ref": reference,
            "text": "读海报，按三行输出：名称；日期时间（YYYY-MM-DD HH:MM—HH:MM）；地点。只读这些，不要摘要正文，不创建日程，看不清写未知。"})
        result.raise_for_status()
        run_id = result.json()["run_id"]
        state = client.get("/v1/state").json()
        run = next(r["body"] for r in state["run"] if r["id"] == run_id)
        with store.engine.connect() as c:
            messages = c.execute(select(store.outbox.c.body).where(store.outbox.c.owner == owner)).scalars().all()
        answer = next(e["payload"]["detail"] for e in messages if e["type"] == "output.answer")
        checks = {"title": "Brain Boost" in answer, "date": "2026-10-23" in answer,
                  "start": "14:00" in answer, "end": "14:45" in answer,
                  "venue": "吕大龙楼" in answer and "1100" in answer,
                  "no_schedule": not state["schedule"] and not state["draft"],
                  "media_removed": not (media.root() / reference).exists(), "run_completed": run["status"] == "completed"}
        report = {"page_source": page, "image_source": url, "sha256": digest,
                  "selected_after_prompt_freeze": True, "copyright": "Tsinghua University, metadata extraction only; image not redistributed",
                  "run_id": run_id, "run": run, "answer": answer, "checks": checks, "passed": all(checks.values())}
        Path("reports/unseen-poster.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        assert report["passed"]
finally:
    app.dependency_overrides.clear()
    media.remove(owner, reference)
    Path("/mnt/pa-data/rokid-pa/tmp/unseen-tsinghua-poster.jpg").unlink(missing_ok=True)
