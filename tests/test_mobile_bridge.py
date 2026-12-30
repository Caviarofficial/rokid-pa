from datetime import datetime, timedelta, timezone
from io import BytesIO
from secrets import token_urlsafe
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

from app.api.main import app, account
from app.api.aiui import token_id
from app.domain import clock, preferences, store


def test_mobile_snapshot_and_first_morning_brief(monkeypatch):
    monkeypatch.setenv("PA_PROFILE", "replay")
    owner = "mobile-" + store.uid()
    now = datetime.now(timezone.utc)
    due = (now + timedelta(minutes=30)).isoformat()
    app.dependency_overrides[account] = lambda: owner
    try:
        with TestClient(app) as client:
            path = "/v1/mobile/snapshot"
            assert client.get(path).json() == {"offline_enabled": False, "reminders": [], "wear_briefing_enabled": False}
            with store.transaction(owner) as db:
                preferences.save(db, owner, {**preferences.read(db, owner),
                    "offline_reminders_enabled": True, "wear_briefing_enabled": True,
                    "quiet_start": 0, "quiet_end": 0, "daily_limit": 2, "proactive_enabled": True})
                public_id = store.put(db, owner, "reminder", {
                    "status": "scheduled", "delivery_count": 0, "title": "个人私密事项", "due_at": due})
                store.put(db, owner, "reminder", {
                    "status": "scheduled", "delivery_count": 0, "purpose": "care", "title": "关怀事项", "due_at": due})
            response = client.get(path)
            assert response.headers["Cache-Control"] == "no-store"
            assert response.json()["reminders"] == [{"id": public_id, "title": "个人私密事项", "due_at": due}]
            with store.transaction(owner) as db:
                clock.set_time(db, owner, "2032-02-01T08:05:00+08:00")
            assert client.get(path).json() == {"offline_enabled": False, "reminders": [], "wear_briefing_enabled": True}
            assert client.post("/v1/mobile/wearing-brief").json() == {"status": "queued"}
            assert client.post("/v1/mobile/wearing-brief").json() == {"status": "skipped"}
            store.publish_outbox()
            with store.transaction(owner) as db:
                rows = db.execute(store.events.select().where(store.events.c.owner == owner)).mappings()
                briefs = [row["body"]["payload"] for row in rows if row["body"]["type"] == "output.brief"]
                assert len(briefs) == 1
                assert "个人私密事项" not in str(briefs)
    finally:
        app.dependency_overrides.pop(account, None)


def test_voice_camera_single_claim_and_first_frame_guard(monkeypatch):
    owner = "voice-camera-" + store.uid()
    monkeypatch.setenv("PA_PROFILE", "live")
    monkeypatch.setenv("PA_AUTH_TOKENS", '{"phone-test-credential":"' + owner + '"}')
    monkeypatch.setenv("PA_VOICE_CAMERA_OWNER", owner)
    card = "rpa_" + token_urlsafe(32)
    window = {"Authorization": "Bearer " + card}
    phone = {"Authorization": "Bearer phone-test-credential", "X-PA-Device": owner + "-phone"}
    with TestClient(app) as client:
        with store.transaction(owner) as db:
            store.put(db, owner, "aiui_session", {"expires_at": (datetime.now(timezone.utc)
                + timedelta(minutes=5)).isoformat()}, token_id(card))
        root = "/v1/aiui/inspection"
        presence = "/v1/mobile/inspection/ready"
        assert client.post(presence, headers={**window, "X-PA-Device": owner + "-phone"}).status_code == 403
        assert client.post(presence, headers={**phone, "X-PA-Device": "other-phone"}).status_code == 403
        assert client.post(presence, headers=phone).json() == {"status": "ready"}
        assert client.post(presence, headers=phone).status_code == 200
        with store.engine.connect() as db:
            assert len(store.listing(db, owner, "phone_camera_relay")) == 1
        capture = uuid4()
        create = {"request_id": str(capture)}
        mobile = "/v1/mobile/inspection/" + str(capture)
        assert client.post(root, headers=phone, json=create).status_code == 403
        assert client.post(root, headers=window, json=create).json()["status"] == "queued"
        assert client.post(root, headers=window, json=create).json()["status"] == "queued"
        assert client.post(mobile + "/claim", headers={**window, "X-PA-Device": owner + "-phone"}).status_code == 403
        assert client.post(mobile + "/claim", headers={**phone, "X-PA-Device": "other-phone"}).status_code == 403
        claimed = client.post(mobile + "/claim", headers=phone).json()["claim"]
        assert client.post(mobile + "/claim", headers=phone).status_code == 409
        headers = {**phone, "X-PA-Capture-Claim": claimed}
        img = BytesIO()
        Image.new("RGB", (16, 16), (0, 0, 0)).save(img, "JPEG")
        assert client.put(mobile + "/frame", headers=headers, content=img.getvalue()).json()["status"] == "failed"
        assert client.get(root + "/" + str(capture), headers=window).json() == {
            "status": "failed", "reason": "dark_camera_frame"}
        assert client.put(mobile + "/frame", headers=headers, content=img.getvalue()).status_code == 409
        with store.engine.connect() as db:
            assert not store.listing(db, owner, "media")
            assert len(db.execute(store.events.select().where(store.events.c.owner == owner)).all()) == 1

        capture = uuid4()
        mobile = "/v1/mobile/inspection/" + str(capture)
        assert client.post(root, headers=window, json={"request_id": str(capture)}).status_code == 200
        claimed = client.post(mobile + "/claim", headers=phone).json()["claim"]
        headers = {**phone, "X-PA-Capture-Claim": claimed}
        img = BytesIO()
        Image.new("RGB", (16, 16), (235, 155, 82)).save(img, "JPEG")
        assert client.put(mobile + "/frame", headers=headers, content=img.getvalue()).json()["status"] == "ready"
        ready = client.get(root + "/" + str(capture), headers=window).json()
        assert ready["status"] == "ready" and ready["media_ref"]

        native_key = token_urlsafe(32)
        monkeypatch.setenv("PA_NATIVE_INSPECTION_KEY", native_key)
        monkeypatch.setenv("PA_NATIVE_INSPECTION_ROUTE", "1")
        monkeypatch.setenv("PA_NATIVE_INSPECTION_UNTIL", (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat())
        native = {"Authorization": "Bearer " + native_key}
        poll = "/v1/glasses/inspection/poll"
        capture = uuid4()
        assert client.post(root, headers=window, json={"request_id": str(capture)}).status_code == 503
        assert client.post(poll, headers=phone).status_code == 401
        assert client.post(poll, headers=native).json() == {"status": "idle"}
        assert client.post(root, headers=window, json={"request_id": str(capture)}).status_code == 200
        assert client.post("/v1/mobile/inspection/" + capture.hex + "/claim", headers=phone).status_code == 409
        task = client.post(poll, headers=native).json()
        assert task["id"] == capture.hex
        assert client.post(poll, headers=native).json() == {"status": "idle"}
        path = "/v1/glasses/inspection/" + capture.hex + "/frame"
        assert client.put(path, headers={**native, "X-PA-Capture-Claim": task["claim"]},
                          content=img.getvalue()).json()["status"] == "ready"
        assert client.get(root + "/" + capture.hex, headers=window).json()["media_ref"]
