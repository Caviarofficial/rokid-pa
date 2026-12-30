import pytest
from fastapi.testclient import TestClient
from app.api.main import app, account
from app.domain import store


@pytest.fixture
def context():
    owner = "acceptance-repair-" + store.uid()
    app.dependency_overrides[account] = lambda: owner
    try:
        with TestClient(app) as client:
            yield client, owner
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("status", ["completed", "failed", "limited"])
def test_cancel_terminal_run_reports_actual_status(context, status):
    client, owner = context
    with store.transaction(owner) as connection:
        identifier = store.put(connection, owner, "run", {"status": status})
    response = client.post(f"/v1/runs/{identifier}/cancel")
    assert response.status_code == 200
    assert response.json()["status"] == status
    with store.engine.connect() as connection:
        assert store.get(connection, owner, identifier)["body"]["status"] == status


@pytest.mark.parametrize("field", ["all_paused", "proactive_enabled"])
@pytest.mark.parametrize("value", ["false", "yes", 1])
def test_preferences_reject_non_boolean_without_changing_state(context, field, value):
    client, _ = context
    before = client.get("/v1/preferences").json()
    assert client.patch("/v1/preferences", json={field: value}).status_code == 422
    assert client.get("/v1/preferences").json() == before


@pytest.mark.parametrize("zone", ["", "/etc/passwd", "../Shanghai"])
def test_invalid_timezone_is_a_client_error_without_changing_state(context, zone):
    client, _ = context
    before = client.get("/v1/preferences").json()
    assert client.patch("/v1/preferences", json={"timezone": zone}).status_code == 422
    assert client.get("/v1/preferences").json() == before
