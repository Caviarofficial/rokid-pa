"""Run all three hand-calculable scenarios from section five of the software plan."""
import io
import json
import time
from datetime import datetime
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.api.main import app, account
from app.domain import store, media
from app.domain.clock import set_time
from app.domain.private_data import seal

fixture = json.loads(Path("tests/fixtures/demo.json").read_text())
font = ImageFont.truetype("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 42)
reports = []
try:
    for case, transport, entry in (("reachable", "驾车", "最晚入场：18:30"),
                                    ("after_work_conflict", "公共交通", "最晚入场：18:30"),
                                    ("unknown_entry_time", "驾车", "入场时间：未标明")):
        owner = "golden-" + case + "-" + store.uid()
        store.initialize()
        with store.transaction(owner) as c:
            store.put(c, owner, "device", {"text": True, "rendered_receipt": True}, owner)
            store.put(c, owner, "memory", {"status": "confirmed", "encrypted": seal("我17:30下班")})
            set_time(c, owner, fixture["reference_time"])
        image = Image.new("RGB", (1000, 430), "white")
        ImageDraw.Draw(image).text((25, 25), "合成展览\n日期：2026-12-11\n" + entry + "\n地点：测试场馆", font=font, fill="black", spacing=16)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        reference = media.upload(owner, buffer.getvalue())["media_ref"]
        app.dependency_overrides[account] = lambda: owner
        with TestClient(app) as client:
            prompt = (f"看海报，读取我的下班时间。从120.1495,30.2423出发，去120.1642,30.2695，查{transport}路线。"
                      "预留10分钟到场。如果下班后赶得上，就生成最晚出发提醒草稿，先等我确认；赶不上请解释冲突。"
                      "以海报的入场时间为准，没标明就先追问，不猜测时间；这次不要联网搜索补信息。")
            response = client.post("/v1/inputs", json={"event_id": store.uid(), "device_id": owner, "media_ref": reference, "text": prompt})
            response.raise_for_status()
            run_id = response.json()["run_id"]
            state = client.get("/v1/state").json()
            run = next(r["body"] for r in state["run"] if r["id"] == run_id)
            with store.engine.connect() as c:
                output = c.execute(select(store.outbox.c.body).where(store.outbox.c.owner == owner)).scalars().all()
            answer = next(m["payload"]["detail"] for m in output if m["type"] == "output.answer")
            steps = [r["body"] for r in state["step"] if r["body"]["run_id"] == run_id]
            checks = {"run_completed": run["status"] == "completed", "no_unconfirmed_schedule": not state["schedule"]}
            if case == "reachable":
                drafts = [d for d in state["draft"] if d["body"]["status"] == "pending"]
                checks["departure_1745"] = len(drafts) == 1 and datetime.fromisoformat(drafts[0]["body"]["due_at"]) == datetime.fromisoformat(fixture["expected_departure"])
                checks["route_35_minutes"] = any(s["tool"] == "route" and s.get("evidence", {}).get("minutes") == 35 for s in steps)
                checks["personal_memory_read"] = any(s["tool"] == "memory_read" for s in steps)
                assert checks["departure_1745"], {"run": run, "drafts": drafts, "answer": answer}
                draft = drafts[0]
                saved = client.post("/v1/actions", json={"event_id": store.uid(), "payload": {
                    "draft_id": draft["id"], "revision": draft["revision"], "action": "confirm"}})
                saved.raise_for_status()
                reminder = saved.json()["reminder_id"]
                client.post("/v1/dev/clock", json={"now": fixture["expected_departure"]}).raise_for_status()
                # Observe the running worker, rather than calling tick directly.
                notification = None
                for _ in range(60):
                    state = client.get("/v1/state").json()
                    notification = next((e for e in state["recent_events"] if e["type"] == "output.reminder"
                        and e["payload"]["reminder_id"] == reminder), None)
                    if notification:
                        break
                    time.sleep(.1)
                checks["worker_published_at_1745"] = notification is not None
                payload = {"reminder_id": reminder, "action": "complete"}
                client.post("/v1/actions", json={"event_id": store.uid(), "payload": payload}).raise_for_status()
                client.post("/v1/actions", json={"event_id": store.uid(), "payload": payload}).raise_for_status()
                state = client.get("/v1/state").json()
                checks["stale_button_no_duplicate"] = (len(state["schedule"]) == 1 and len(state["reminder"]) == 1
                    and state["reminder"][0]["body"]["status"] == "completed")
            else:
                checks["no_draft"] = not state["draft"]
                if case == "after_work_conflict":
                    checks["route_60_minutes"] = any(s["tool"] == "route" and s.get("evidence", {}).get("minutes") == 60 for s in steps)
                    checks["conflict_explained"] = "17:20" in answer and any(t in answer for t in ("赶不上", "来不及", "早于", "冲突"))
                else:
                    checks["asks_missing_time"] = (any(t in answer for t in ("未标明", "没有", "没写", "未知", "不确定", "几点", "缺少"))
                                                    and "18:30" not in answer and "17:45" not in answer)
                    checks["no_unrequested_search"] = not any(s["tool"] == "search" for s in steps)
            report = {"case": case, "run_id": run_id, "answer": answer, "checks": checks, "steps": steps,
                      "reported_tokens": run.get("usage", {}).get("total_tokens", 0), "passed": all(checks.values())}
            reports.append(report)
            print(case, checks, flush=True)
finally:
    app.dependency_overrides.clear()
result = {"model": "actual configured model", "queries": "explicit deterministic fixtures: driving35/transit60 minutes",
          "channel": "HTTP/API+ledger; worker runs separately; browser rendering is verified in browser-smoke.json",
          "cases": reports, "passed": len(reports) == 3 and all(r["passed"] for r in reports)}
Path("reports/golden-scenarios.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
assert result["passed"], result
