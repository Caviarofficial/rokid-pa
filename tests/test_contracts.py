import io
import pytest
from PIL import Image
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.domain import store, media
from app.api.main import app, account
from app.ports.protocol import Registration, Action, Receipt, DeviceInput


@pytest.fixture
def client():
    owner = "contract-" + store.uid()
    app.dependency_overrides[account] = lambda: owner
    with TestClient(app) as client:
        yield client, owner
    app.dependency_overrides.clear()


def test_text_only_and_receipt_deduplication(client):
    client, owner = client
    assert client.post("/v1/devices/register", json={"device_id": owner, "capabilities": {"text": True}}).is_success
    with store.transaction(owner) as c:
        message_id = store.emit(c, owner, {"type": "output.answer", "payload": {"lines": ["测试"]}})
    store.publish_outbox()
    body = {"device_id": owner, "message_id": message_id, "status": "rendered"}
    assert client.post("/v1/receipts", json=body).status_code == 422
    body["status"] = "accepted"
    assert client.post("/v1/receipts", json=body).is_success
    assert client.post("/v1/receipts", json=body).is_success
    with store.engine.connect() as c:
        assert len(store.listing(c, owner, "receipt")) == 1


def test_released_aiui_can_register_its_camera_capability(client):
    api, owner = client
    response = api.post("/v1/devices/register", json={
        "device_id": owner, "capabilities": {"text": True, "audio": True, "photo": True},
    })
    assert response.status_code == 200
    assert response.json()["capabilities"] == {"text": True, "audio": True, "camera": True, "rendered_receipt": False}


def test_rejecting_a_voice_memory_candidate_does_not_clear_conversation(client):
    from app.domain.private_data import seal

    api, owner = client
    with store.transaction(owner) as db:
        candidate = store.put(db, owner, "memory", {"status": "pending", "encrypted": seal("测试记忆")})
        conversation = store.put(db, owner, "conversation", {"encrypted": seal("原对话")})

    assert api.delete(f"/v1/memories/{candidate}?revision=2").status_code == 409
    assert api.delete(f"/v1/memories/{candidate}?revision=1").json() == {"status": "deleted"}
    with store.transaction(owner) as db:
        assert store.get(db, owner, conversation, "conversation")
        assert store.get(db, owner, candidate, "memory")["body"] == {"status": "deleted"}


def test_eye_voice_poll_selects_one_run_without_returning_account_history(client):
    from app.domain.private_data import seal

    api, owner = client
    headers = {"Authorization": "Bearer rpa_" + "v" * 43}
    with store.transaction(owner) as db:
        current = store.put(db, owner, "run", {"status": "completed"})
        old = store.put(db, owner, "run", {"status": "completed"})
        store.put(db, owner, "memory", {"encrypted": seal("历史记忆"), "status": "confirmed", "source_run": old})
        for identifier in (current, old):
            store.emit(db, owner, {"type": "output.answer", "run_id": identifier,
                                  "payload": {"lines": ["完成"], "status": "completed"}})
    store.publish_outbox()
    response = api.get("/v1/state", params={"voice_run": current}, headers=headers)
    assert response.status_code == 200
    assert response.json()["memory"] == []
    assert [row["run_id"] for row in response.json()["recent_events"]] == [current]
    assert "run" not in response.json()
    assert api.get("/v1/state", params={"voice_run": "unknown"}, headers=headers).status_code == 404


def test_phone_bridge_keeps_replies_inline_and_native_reminders_single_channel(client, monkeypatch):
    import asyncio
    import json
    from types import SimpleNamespace

    from app.api.main import stream

    _, owner = client
    with store.transaction(owner) as db:
        run = store.put(db, owner, "run", {"device_id": "aiui-example"})
        phone_run = store.put(db, owner, "run", {"device_id": "phone-workbench"})
        outputs = [("output.confirm", run), ("output.answer", run), ("output.confirm", phone_run),
                   ("output.answer", phone_run), ("output.answer", None), ("output.reminder", run)]
        for kind, run_id in outputs:
            store.emit(db, owner, {"type": kind, "run_id": run_id, "payload": {"lines": ["测试"]}})
    store.publish_outbox()

    async def read_batch(user_agent, surface=""):
        class Request:
            headers = {"user-agent": user_agent}

            async def is_disconnected(self):
                return False

        response = await stream(Request(), owner=owner, surface=surface)
        frames = []
        try:
            for _ in outputs:
                chunk = await anext(response.body_iterator)
                frames.append(json.loads(chunk.split("\ndata: ", 1)[1]))
        finally:
            await response.body_iterator.aclose()
        return frames

    mobile = asyncio.run(read_batch("Dalvik/2.1.0"))
    desktop = asyncio.run(read_batch("Mozilla/5.0"))
    assert [frame["type"] for frame in mobile].count("state.changed") == 5
    assert [frame["type"] for frame in mobile].count("output.reminder") == 1
    assert [frame["message_id"] for frame in mobile] == [frame["message_id"] for frame in desktop]
    assert {frame["type"] for frame in desktop} == {"output.confirm", "output.answer", "output.reminder"}

    monkeypatch.setattr("app.api.aiui.configured_channel", lambda: SimpleNamespace(bindings={owner: {}}))
    native_only = asyncio.run(read_batch("Test client", "phone_bridge"))
    assert [frame["type"] for frame in native_only] == ["state.changed"] * len(outputs)
    assert [frame["message_id"] for frame in native_only] == [frame["message_id"] for frame in desktop]
    assert all("payload" not in frame for frame in native_only)


def test_cached_aiui_gets_full_draft_without_changing_saved_title(client):
    from datetime import timedelta
    from app.api.aiui import now, token_id
    from app.domain import service
    from app.domain.private_data import seal

    api, owner = client
    device_id = "aiui-" + store.uid()
    token = "rpa_" + "a" * 43
    with store.transaction(owner) as db:
        store.put(db, owner, "aiui_session", {
            "device": device_id, "expires_at": (now() + timedelta(days=1)).isoformat(),
        }, token_id(token))
        store.put(db, owner, "device", {"rendered_receipt": True}, device_id)
        run = store.put(db, owner, "run", {
            "status": "running", "device_id": device_id, "source_encrypted": seal("两分钟后提醒我喝水"),
        })
    draft = service.draft(owner, {"title": "喝水", "due_at": "2030-01-01T12:00:00+08:00"}, run)
    card = api.get("/v1/state", headers={"Authorization": "Bearer " + token}).json()["draft"][0]["body"]
    assert card["title"] == "听到 · 两分钟后提醒我喝水\n新建提醒 · 喝水\n时间 · 2030-01-01 12:00"
    assert api.get("/v1/state").json()["draft"][0]["body"]["title"] == "喝水"
    result = service.action(owner, store.uid(), {**draft, "action": "confirm"})
    with store.transaction(owner) as db:
        assert store.get(db, owner, result["reminder_id"])["body"]["title"] == "喝水"


def test_new_aiui_input_retires_old_card_and_only_new_card_can_commit(client, monkeypatch):
    from datetime import timedelta
    from app.domain import service
    monkeypatch.setenv("PA_PROFILE", "replay")
    api, owner = client
    device_id = "aiui-" + store.uid()
    assert api.post("/v1/devices/register", json={"device_id": device_id}).is_success

    def ask(text, title, hour):
        response = api.post("/v1/inputs", json={
            "device_id": device_id, "event_id": store.uid(), "text": text,
            "replay_tools": [{"name": "reminder_propose", "arguments":
                              {"title": title, "due_at": f"2030-01-01T{hour}:00:00+08:00"}}],
        })
        assert response.is_success, response.text
        return response.json()["run_id"]

    old_run = ask("三点提醒我喝水", "喝水", "15")
    new_run = ask("不对，四点提醒我吃药", "吃药", "16")
    drafts = {row["body"]["run_id"]: row for row in api.get("/v1/state").json()["draft"]}
    assert drafts[old_run]["body"]["status"] == "superseded"
    assert drafts[new_run]["body"]["status"] == "pending"
    assert service.action(owner, store.uid(),
                          {"draft_id": drafts[old_run]["id"], "revision": 1, "action": "confirm"})["status"] == "superseded"
    assert service.action(owner, store.uid(),
                          {"draft_id": drafts[new_run]["id"], "revision": 1, "action": "confirm"})["status"] == "committed"
    assert [row["body"]["title"] for row in api.get("/v1/state").json()["reminder"]] == ["吃药"]

    expired = ask("五点提醒我喝水", "喝水", "17")
    draft = next(row for row in api.get("/v1/state").json()["draft"] if row["body"]["run_id"] == expired)
    original_time = service.now()
    monkeypatch.setattr(service, "now", lambda: original_time + timedelta(seconds=91))
    with pytest.raises(HTTPException, match="draft expired"):
        service.action(owner, store.uid(), {"draft_id": draft["id"], "revision": 1, "action": "confirm"})


def test_native_review_is_visible_and_clears_after_reminder_completion(client, monkeypatch):
    from types import SimpleNamespace
    from app.api import aiui
    from app.domain import service
    api, owner = client
    monkeypatch.setattr(aiui, "configured_channel", lambda: SimpleNamespace(bindings={owner: {}}))
    with store.transaction(owner) as db:
        due_at = store.timestamp()
        reminder = store.put(db, owner, "reminder", {"title": "喝水", "due_at": due_at,
                              "status": "delivered", "delivery_count": 1})
        store.emit(db, owner, {"type": "reminder.native_review", "payload": {
            "reminder_id": reminder, "delivery_attempt": 1, "status": "unresolved",
            "due_at": due_at, "lines": ["请核对镜片提醒 · 喝水"],
        }})
    assert len(api.get("/v1/state").json()["native_reminder_reviews"]) == 1
    assert api.get("/v1/aiui/reminders").json()["reminders"][0]["lines"] == ["请核对镜片提醒 · 喝水"]
    service.action(owner, store.uid(), {"reminder_id": reminder, "action": "complete"})
    assert api.get("/v1/state").json()["native_reminder_reviews"] == []
    assert api.get("/v1/aiui/reminders").json()["reminders"] == []


def test_rokid_notification_enrollment_cannot_be_overwritten(client):
    from datetime import timedelta
    import secrets
    from app.api.aiui import PAIR_OWNER, digest, now

    api, _ = client
    token = secrets.token_urlsafe(32)
    key = "aiui-notification-enrollment:" + digest(token)
    with store.transaction(PAIR_OWNER) as db:
        store.put(db, PAIR_OWNER, "aiui_notification_enrollment",
                  {"expires_at": (now() + timedelta(minutes=5)).isoformat()}, key)
    url = "/v1/aiui/notification-enrollment"
    assert api.post(url, json={"token": token, "account_id": "first-account"}).is_success
    assert api.post(url, json={"token": token, "account_id": "first-account"}).is_success
    assert api.post(url, json={"token": token, "account_id": "other-account"}).status_code == 409
    assert api.post(url, json={"token": secrets.token_urlsafe(32), "account_id": "other-account"}).status_code == 404


def test_rokid_recovery_requires_verified_identity_for_the_existing_account(client, monkeypatch):
    from types import SimpleNamespace
    import httpx
    from app.api import aiui

    api, owner = client
    monkeypatch.setattr(aiui, "configured_channel", lambda: SimpleNamespace(
        key="synthetic-key", bindings={owner: {"account_id": "daily-rokid"}}))
    checked = []

    def verify(url, *, json, timeout):
        assert url.endswith("/checkAccountCode") and timeout == 5
        assert json["accountId"] == "daily-rokid" and json["developerSk"] == "synthetic-key"
        accepted = json["code"] == "accepted-code-123456" and json["code"] not in checked
        checked.append(json["code"])
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"code": 1, "data": {"checkResult": accepted}})

    monkeypatch.setattr(aiui.httpx, "post", verify)
    url = "/v1/aiui/recover-session"
    request = {"account_id": "daily-rokid", "code": "accepted-code-123456",
               "device": "aiui-00000000-0000-0000-0000-000000000000"}
    assert api.post(url, json={**request, "account_id": "unbound"}).status_code == 403
    assert not checked
    assert api.post(url, json={**request, "code": "rejected-code-123456"}).status_code == 403
    response = api.post(url, json=request)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert aiui.session_owner(response.json()["token"]) == owner
    assert api.post(url, json=request).status_code == 403


def test_protocol_rejects_unknown_fields_and_invalid_actions(client):
    client, owner = client
    assert client.post("/v1/devices/register", json={"device_id": owner, "owner": "someone-else"}).status_code == 422
    assert client.post("/v1/actions", json={"event_id": "e", "payload": {"action": "purchase"}}).status_code == 422
    assert client.post("/v1/receipts", json={"device_id": owner, "message_id": "m", "status": "invented"}).status_code == 422


def test_upload_scope_and_revocation(client):
    client, owner = client
    image = io.BytesIO()
    Image.new("RGB", (32, 32), "green").save(image, format="PNG")
    response = client.post("/v1/media", files={"file": ("poster.png", image.getvalue(), "image/png")})
    assert response.is_success, response.text
    identifier = response.json()["media_ref"]
    assert media.data_url(owner, identifier).startswith("data:image/jpeg;base64,")
    with pytest.raises(HTTPException):
        media.data_url("another-account", identifier)
    assert client.delete("/v1/media/" + identifier).is_success
    assert not (media.root() / identifier).exists()
    with pytest.raises(HTTPException):
        media.data_url(owner, identifier)


def test_invalid_image_rejected(client):
    client, _ = client
    assert client.post("/v1/media", files={"file": ("fake.png", b"<script>test</script>", "image/png")}).status_code == 415


def test_eye_upload_rejects_black_frames_without_storing_them(client):
    api, owner = client
    image = io.BytesIO()
    Image.new("RGB", (32, 32), "black").save(image, format="PNG")
    result = api.post("/v1/media?validate_frame=true", files={"file": ("frame.png", image.getvalue(), "image/png")})
    assert result.status_code == 422 and result.json()["detail"] == "dark_camera_frame"
    with store.engine.connect() as db:
        assert not store.listing(db, owner, "media")


def test_media_revocation_fences_late_model_write(client):
    client, owner = client
    from app.domain import service
    image = io.BytesIO()
    Image.new("RGB", (32, 32), "green").save(image, format="PNG")
    identifier = media.upload(owner, image.getvalue())["media_ref"]
    with store.transaction(owner) as c:
        run_id = store.put(c, owner, "run", {"status": "running", "media_ref": identifier})
    pending = service.draft(owner, {"title": "图片派生事项", "due_at": "2030-01-01T12:00:00+08:00"}, run_id)
    assert client.delete("/v1/media/" + identifier).is_success
    with store.engine.connect() as c:
        assert store.get(c, owner, run_id)["body"]["status"] == "cancelled"
        assert store.get(c, owner, pending["draft_id"])["body"]["status"] == "superseded"
    with pytest.raises(HTTPException):
        service.draft(owner, {"title": "晚到识别结果", "due_at": "2030-01-01T12:00:00+08:00"}, run_id)


def test_schemas_match_runtime():
    import json
    from pathlib import Path
    for model in [Registration, Action, Receipt, DeviceInput]:
        schema = json.loads((Path("contracts") / (model.__name__ + ".schema.json")).read_text())
        assert schema == model.model_json_schema()

def test_private_context_encryption_and_forgetting(client):
    client, owner = client
    from app.domain.private_data import append, history
    append(owner, "user", "合成私密内容")
    with store.engine.connect() as c:
        row = store.listing(c, owner, "conversation")[0]
        assert "合成私密内容" not in str(row)
    assert history(owner)[0]["content"] == "合成私密内容"
    from app.harness.tools import execute
    identifier = execute(owner, "", "memory_propose", {"text": "合成偏好"})["memory_id"]
    client.delete("/v1/memories/" + identifier)
    assert history(owner) == []

def test_forgetting_cancels_inflight_derivatives(client):
    client, owner = client
    from app.harness.tools import execute
    from app.domain import service
    candidate = execute(owner, "", "memory_propose", {"text": "待撤回"})["memory_id"]
    with store.transaction(owner) as c:
        run_id = store.put(c, owner, "run", {"status": "running"})
    pending = service.draft(owner, {"title": "派生提醒", "due_at": "2030-01-01T12:00:00+08:00"}, run_id)
    assert client.delete("/v1/memories/" + candidate).is_success
    with store.engine.connect() as c:
        assert store.get(c, owner, run_id)["body"]["status"] == "cancelled"
        assert store.get(c, owner, pending["draft_id"])["body"]["status"] == "superseded"
    with pytest.raises(HTTPException):
        service.draft(owner, {"title": "晚到草稿", "due_at": "2030-01-01T12:00:00+08:00"}, run_id)

def test_forgetting_publishes_a_clear_cursor_once_and_revokes_old_replies(client):
    client, owner = client
    from app.harness.tools import execute
    candidate = execute(owner, "", "memory_propose", {"text": "合成标记"})["memory_id"]
    with store.transaction(owner) as connection:
        old = store.emit(connection, owner, {"type": "output.answer", "payload": {"lines": ["合成标记"]}})
        reminder = store.emit(connection, owner, {"type": "output.reminder", "payload": {"lines": ["喝水"]}})
    store.publish_outbox()
    assert client.get("/v1/messages/" + old).json()["payload"]["lines"] == ["合成标记"]
    assert client.delete("/v1/memories/" + candidate).is_success
    state = client.get("/v1/state").json()
    cutoff = state["conversation_clear_cursor"]
    assert cutoff == state["cursor"]
    assert state["recent_events"][-1]["type"] == "conversation.cleared"
    response = client.get("/v1/messages/" + old)
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["payload"]["status"] == "cleared"
    assert client.get("/v1/messages/" + reminder).json()["payload"]["lines"] == ["喝水"]
    with store.transaction(owner) as connection:
        new = store.emit(connection, owner, {"type": "output.answer", "payload": {"lines": ["新回复"]}})
    assert client.delete("/v1/memories/" + candidate).is_success
    assert client.get("/v1/state").json()["conversation_clear_cursor"] == cutoff
    assert client.get("/v1/messages/" + new).json()["payload"]["lines"] == ["新回复"]

def test_memory_export_respects_owner_and_deletion(client):
    client, owner = client
    from app.harness.tools import execute
    identifier = execute(owner, "", "memory_propose", {"text": "合成导出记录"})["memory_id"]
    response = client.get("/v1/memories/export")
    assert response.is_success
    assert response.json()["memories"][0]["body"]["text"] == "合成导出记录"
    assert "encrypted" not in response.json()["memories"][0]["body"]
    client.delete("/v1/memories/" + identifier)
    assert client.get("/v1/memories/export").json()["memories"] == []

def test_wire_version_is_explicit(client):
    client, owner = client
    assert client.get("/v1/protocol").json()["versions"] == [1]
    assert client.post("/v1/devices/register", json={"v": 2, "device_id": owner}).status_code == 422
    assert client.post("/v1/devices/register", json={"v": 1, "device_id": owner}).is_success


def test_live_profile_closes_simulation_controls(client, monkeypatch):
    client, owner = client
    monkeypatch.setenv("PA_PROFILE", "live")
    assert client.post("/v1/devices/register", json={"device_id": owner}).is_success
    for path in ("/v1/dev/drafts", "/v1/dev/clock", "/v1/dev/faults"):
        assert client.post(path, json={}).status_code == 404
    assert client.post("/v1/inputs", json={"event_id": store.uid(), "device_id": owner,
        "text": "测试", "replay_tools": []}).status_code == 403
    with store.engine.connect() as c:
        assert store.listing(c, owner, "run") == []


def test_shared_contract_examples_validate():
    import json
    from pathlib import Path
    from app.ports.device import DeviceOutput
    models = {m.__name__: m for m in (Registration, Action, Receipt, DeviceInput, DeviceOutput)}
    for path in Path("contracts/examples").glob("*.json"):
        name = path.name.split(".")[0]
        if name in models:
            models[name].model_validate(json.loads(path.read_text()))

def test_account_auth_handles_non_ascii_tokens():
    from app.api.main import account
    with pytest.raises(HTTPException) as error:
        account("Bearer é")
    assert error.value.status_code == 401
    with pytest.raises(HTTPException):
        account("demo-alice-local")


def test_window_context_survives_rokid_recovery_and_requires_same_account(client, monkeypatch):
    from types import SimpleNamespace
    import httpx
    from app.api import aiui

    api, owner = client
    monkeypatch.setattr(aiui, "configured_channel", lambda: SimpleNamespace(key="test", bindings={
        owner: {"account_id": "test-rokid"},
        "other-" + owner: {"account_id": "other-rokid"},
    }))
    monkeypatch.setattr(aiui.httpx, "post", lambda url, **kwargs: httpx.Response(
        200, request=httpx.Request("POST", url), json={"code": 1, "data": {"checkResult": True}}))

    def recover(account_id):
        return api.post("/v1/aiui/recover-session", json={"account_id": account_id, "window": True,
                         "code": "test-proof-123456", "device": "aiui-" + "a" * 36}).json()

    first = recover("test-rokid")
    second = recover("test-rokid")
    other = recover("other-rokid")
    assert first["device"] == second["device"] != other["device"]
    assert first["token"] != second["token"]
    path = "/v1/aiui/window-context"
    auth = lambda session: {"Authorization": "Bearer " + session["token"]}
    saved = {"decision": {"code": "0808"}, "reply": {"runId": "example"}}
    assert api.put(path, json=saved, headers=auth(first)).status_code == 200
    assert api.get(path, headers=auth(second)).json() == {**saved, "revision": 1}
    assert api.put(path, json=saved, headers=auth(second)).status_code == 409
    assert api.get(path, headers=auth(other)).status_code == 403
    assert api.get(path).status_code == 403
