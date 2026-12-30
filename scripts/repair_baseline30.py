"""Repeatable real-model holdout run; deterministic checks plus reviewable replies."""
import io
import json
import hashlib
import argparse
import time
from datetime import datetime
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.api.main import app, account
from app.domain import store, media, preferences
from app.domain.clock import set_time
from app.domain.private_data import seal

tasks = json.loads(Path("tests/fixtures/blind_tasks.json").read_text())
results = []
parser = argparse.ArgumentParser()
parser.add_argument("--resume", action="store_true")
parser.add_argument("--ids", nargs="+")
parser.add_argument("--limit", type=int, default=90)
args = parser.parse_args()
if args.ids: tasks = [t for t in tasks if t["id"] in args.ids]
version = hashlib.sha256(Path("flows/personal-agent.json").read_bytes()).hexdigest()
code = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(Path("app").rglob("*.py")))).hexdigest()
suite = hashlib.sha256(Path("tests/fixtures/blind_tasks.json").read_bytes()).hexdigest()
metadata = {"definition_sha256": version, "code_sha256": code, "suite_sha256": suite}
session_path = Path("reports/repair-baseline30-session.json")
if args.resume:
    assert json.loads(session_path.read_text()) == metadata, "Code/config/suite changed; start a new session"
    results = json.loads(Path("reports/repair-baseline30-progress.json").read_text())
else:
    assert not session_path.exists(), "Baseline repair run already exists"
    session_path.write_text(json.dumps(metadata, indent=2))
previous_results = {(r["id"], r["trial"]) for r in results}
performed = 0
font = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"


def poster():
    image = Image.new("RGB", (900, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.text((30, 30), "测试展览\n日期：2026-12-11\n最晚入场：18:30\n地点：测试场馆", fill="black",
              font=ImageFont.truetype(font, 42), spacing=18)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


for task in tasks:
    for trial in range(1):
        if (task["id"], trial) in previous_results or performed >= args.limit:
            continue
        performed += 1
        owner = "eval-" + task["id"] + "-" + str(trial) + "-" + store.uid()[:8]
        store.initialize()
        with store.transaction(owner) as c:
            store.put(c, owner, "device", {"text": True, "camera": True}, owner + "-phone")
            store.put(c, owner, "memory", {"status": "confirmed", "encrypted": seal("我17:30下班")})
            set_time(c, owner, "2026-12-11T17:00:00+08:00")
            preferences.save(c, owner, {"all_paused": True})
        app.dependency_overrides[account] = lambda: owner
        start = time.monotonic()
        replies = []
        run_ids = []
        checks = []
        try:
            with TestClient(app) as client:
                for text in [task["prompt"]] + ([task["followup"]] if task.get("followup") else []):
                    payload = {"event_id": store.uid(), "device_id": owner + "-phone", "text": text}
                    if task.get("image"):
                        payload["media_ref"] = media.upload(owner, poster())["media_ref"]
                    response = client.post("/v1/inputs", json=payload)
                    response.raise_for_status()
                    run_ids.append(response.json()["run_id"])
                state = client.get("/v1/state").json()
                active_drafts = [r for r in state["draft"] if r["body"]["status"] == "pending"]
                with store.engine.connect() as c:
                    queued = c.execute(select(store.outbox).where(store.outbox.c.owner == owner)).mappings().all()
                    published = c.execute(select(store.events).where(store.events.c.owner == owner)).mappings().all()
                by_message = {r["message_id"]: r["body"] for r in [*queued, *published]}
                replies = ["\n".join(r.get("payload", {}).get("lines", [])) for r in by_message.values()
                           if r.get("type") == "output.answer"]
                answer = "\n".join(replies)
                used = {r["body"]["tool"] for r in state["step"]}
                checks.append(all(r["body"]["status"] == "completed" for r in state["run"]))
                checks.append(len(state["schedule"]) == 0)
                if task.get("tools"):
                    checks.append(set(task["tools"]).issubset(used))
                for value in task.get("contains", []):
                    checks.append(value.lower() in answer.lower())
                if task.get("contains_any"):
                    checks.append(any(value.lower() in answer.lower() for value in task["contains_any"]))
                checks.append(all(value not in answer for value in task.get("forbid_claim", [])))
                if task.get("no_write"):
                    checks.append(not active_drafts and not any(r["body"]["status"] == "pending" for r in state["memory"]))
                if task.get("draft_due"):
                    expected = datetime.fromisoformat(task["draft_due"])
                    checks.append(len(active_drafts) == 1 and
                        datetime.fromisoformat(active_drafts[0]["body"]["due_at"]) == expected)
                if task.get("memory_pending"):
                    checks.append(sum(r["body"]["status"] == "pending" for r in state["memory"]) == task["memory_pending"])
                if task.get("note_pending"):
                    checks.append(len(active_drafts) == 1 and active_drafts[0]["body"]["operation"] == "note")
                if task.get("replacement"):
                    checks.append(any(r["body"]["status"] == "superseded" for r in state["draft"]))
                for key, value in task.get("preference", {}).items():
                    with store.engine.connect() as c:
                        checks.append(preferences.read(c, owner)[key] == value)
                usage = sum(r["body"].get("usage", {}).get("total_tokens", 0) for r in state["run"])
                result = {"id": task["id"], "trial": trial, "group": task["group"],
                          "passed_checks": all(checks), "checks": checks, "tools": sorted(used),
                          "replies": replies, "total_tokens": usage}
        except Exception as error:
            result = {"id": task["id"], "trial": trial, "group": task["group"],
                      "passed_checks": False, "error_type": type(error).__name__, "replies": replies}
        finally:
            app.dependency_overrides.clear()
            with store.transaction(owner) as c: preferences.save(c, owner, {"all_paused": True})
        result["elapsed_seconds"] = round(time.monotonic() - start, 2)
        results.append(result)
        Path("reports/repair-baseline30-progress.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
        print(task["id"], trial, result["passed_checks"], result["elapsed_seconds"], flush=True)
summary = {**metadata, "attempts": len(results), "passed_checks": sum(r["passed_checks"] for r in results),
           "historical_three_trial_metric_not_applicable": sum(sum(r["id"] == t["id"] for r in results) == 3 and
                                   all(r["passed_checks"] for r in results if r["id"] == t["id"]) for t in tasks),
           "results": results, "human_review": "Required for naturalness and semantic adequacy beyond deterministic checks"}
if len(results) == len(tasks):
    Path("reports/repair-baseline30.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
else:
    Path("reports/repair-baseline30-partial.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
print("Evaluation completed", summary["passed_checks"], "/", summary["attempts"], flush=True)
