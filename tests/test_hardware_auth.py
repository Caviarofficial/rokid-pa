import pytest
from fastapi import HTTPException
from app.api.main import account


@pytest.mark.parametrize("token,owner", [("demo-hardware-local", "hardware"), ("demo-hardware-qa-local", "hardware-qa")])
def test_hardware_demo_account_is_separate_and_replay_only(monkeypatch, token, owner):
    monkeypatch.setenv("PA_PROFILE", "replay")
    monkeypatch.setenv("PA_QUERY_MODE", "replay")
    assert account("Bearer " + token) == owner
    assert account("Bearer demo-alice-local") == "alice"
    monkeypatch.setenv("PA_PROFILE", "live")
    monkeypatch.setenv("PA_QUERY_MODE", "live")
    monkeypatch.setenv("PA_AUTH_TOKENS", "{}")
    with pytest.raises(HTTPException) as denied:
        account("Bearer " + token)
    assert denied.value.status_code == 401
