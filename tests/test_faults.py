import httpx
import pytest
from app.domain import store, faults
from app.harness.tools import execute


def test_external_tool_failure_controls_are_scoped_and_disabled_in_live(monkeypatch):
    store.initialize()
    owner = "fault-controls-" + store.uid()
    monkeypatch.setenv("PA_PROFILE", "replay")
    with store.transaction(owner) as c:
        faults.save(c, owner, {"tool_rate_limited": True})
    assert execute(owner, "", "search", {"query": "synthetic"})["code"] == "rate_limited"
    assert execute("other-" + owner, "", "search", {"query": "synthetic"})["mode"] == "fixture"
    with store.transaction(owner) as c:
        faults.save(c, owner, {"tool_rate_limited": False, "tool_timeout": True})
    with pytest.raises(httpx.ReadTimeout):
        execute(owner, "", "search", {"query": "synthetic"})
    monkeypatch.setenv("PA_PROFILE", "live")
    with store.engine.connect() as c:
        assert not any(faults.read(c, owner).values())
