"""Real image + real OSRM route + native model loop + confirmed write."""
import io
import json
import math
import os
from datetime import datetime, timedelta
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from fastapi.testclient import TestClient
from app.api.main import app, account
from app.domain import store, media
from app.domain.clock import set_time
from app.domain.private_data import seal

os.environ["PA_QUERY_MODE"] = "live"  # Trusted server configuration, never a client parameter.
owner = "poster-live-" + store.uid()
store.initialize()
with store.transaction(owner) as c:
    store.put(c, owner, "device", {"text": True, "camera": True}, owner + "-phone")
    store.put(c, owner, "memory", {"status": "confirmed", "encrypted": seal("我17:30下班")})
    set_time(c, owner, "2026-12-11T17:00:00+08:00")
image = Image.new("RGB", (1100, 520), "white")
ImageDraw.Draw(image).text((30, 30),
    "软件联调展览（合成海报）\n日期：2026-12-11\n最晚入场：18:30\n地点坐标：120.1642,30.2695",
    fill="black", font=ImageFont.truetype("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 44), spacing=20)
buffer = io.BytesIO()
image.save(buffer, format="PNG")
app.dependency_overrides[account] = lambda: owner
try:
    with TestClient(app) as client:
        reference = media.upload(owner, buffer.getvalue())["media_ref"]
        response = client.post("/v1/inputs", json={"event_id": store.uid(), "device_id": owner + "-phone",
            "media_ref": reference, "text": "读海报，查我的下班时间，从120.1495,30.2423驾车到海报地点。"
            "调用route查询真实路线，路程分钟向上取整，提前10分钟到场。若下班后赶得上，生成最晚出发提醒草稿，"
            "标题为展览出发。先用clock确认今天日期和时区。不要自行保存。"})
        response.raise_for_status()
        run_id = response.json()["run_id"]
        state = client.get("/v1/state").json()
        run = next(r for r in state["run"] if r["id"] == run_id)
        steps = [r["body"] for r in state["step"] if r["body"]["run_id"] == run_id]
        assert run["body"]["status"] == "completed", run["body"]
        route = next(s["evidence"] for s in steps if s["tool"] == "route")
        assert route["mode"] == "live" and route["source"].startswith("https://router.project-osrm.org")
        expected = datetime.fromisoformat("2026-12-11T18:30:00+08:00") - timedelta(minutes=math.ceil(route["minutes"]) + 10)
        drafts = [r for r in state["draft"] if r["body"]["status"] == "pending"]
        assert len(drafts) == 1 and not state["schedule"]
        draft = drafts[0]
        assert datetime.fromisoformat(draft["body"]["due_at"]) == expected, draft["body"]
        confirmation = client.post("/v1/actions", json={"event_id": store.uid(), "payload": {
            "draft_id": draft["id"], "revision": draft["revision"], "action": "confirm"}})
        confirmation.raise_for_status()
        assert len(client.get("/v1/state").json()["schedule"]) == 1
        report = {"status": "passed", "model": os.getenv("MODEL_NAME"), "run": run["body"],
            "steps": steps, "expected_departure": expected.isoformat(), "actual_departure": draft["body"]["due_at"],
            "before_confirmation": 0, "after_confirmation": 1,
            "image": "synthetic Chinese poster read by actual vision model", "route": "actual OSRM public demo, no live traffic",
            "clock": "virtual 2026-12-11 17:00 Asia/Shanghai", "price": "provider billing statement required for monetary cost"}
        Path("reports/poster-live.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(json.dumps(report, ensure_ascii=False, indent=2))
finally:
    app.dependency_overrides.clear()
