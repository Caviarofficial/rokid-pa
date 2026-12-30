import json

import httpx
import pytest

from app.adapters import langflow


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
def test_only_failed_connection_can_fall_back_to_private_runtime(monkeypatch, tmp_path, failure):
    monkeypatch.setenv("PA_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("PA_LANGFLOW_TRANSPORT", "flow")
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "langflow-flow.json").write_text(json.dumps({"flow_id": "test-flow", "api_key": "test-key"}))
    (keys / "runtime.key").write_text("test-runtime-key")
    monkeypatch.setattr(langflow.invocations, "create", lambda *args: "one-ticket")
    monkeypatch.setattr(langflow.invocations, "result", lambda owner, ticket: (owner, ticket))

    ports = []

    def handle(request):
        ports.append(request.url.port)
        if request.url.port == 7860:
            raise failure("injected transport failure", request=request)
        assert request.url.path == "/invoke-ticket"
        assert json.loads(request.content) == {"ticket": "one-ticket"}
        return httpx.Response(200, json={})

    client = httpx.Client
    monkeypatch.setattr(langflow.httpx, "Client", lambda **kwargs: client(
        transport=httpx.MockTransport(handle), **kwargs))

    if failure is httpx.ConnectError:
        assert langflow.invoke("test-owner", "test-run", "", []) == ("test-owner", "one-ticket")
        assert ports == [7860, 8788]
    else:
        with pytest.raises(httpx.ReadTimeout):
            langflow.invoke("test-owner", "test-run", "", [])
        assert ports == [7860]
