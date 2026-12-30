"""Drive the real native agent loop with deterministic adversarial model responses."""
import json
import os
import time
from pathlib import Path
from typing import Any
from pydantic import PrivateAttr
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from app.domain import store, faults

original_engine = store.engine
database = "pa_budget_" + store.uid()[:16]
storage = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa")) / "verification" / database
storage.mkdir(parents=True)
os.environ["PA_STORAGE_ROOT"] = str(storage)
os.environ["PA_PROFILE"] = "replay"
with original_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
    c.exec_driver_sql('CREATE DATABASE "' + database + '"')
store.engine = create_engine(original_engine.url.set(database=database))
store.initialize()
from app.harness import langflow_runtime as runtime
from fastapi import HTTPException
from fastapi.responses import JSONResponse

@runtime.app.exception_handler(HTTPException)
async def diagnose_probe_failure(request, error):
    # This isolated process only contains synthetic fixtures and a fake model.
    if error.__context__:
        import traceback
        traceback.print_exception(error.__context__)
    return JSONResponse(status_code=error.status_code, content={"detail": error.detail})


class AdversarialModel(BaseChatModel):
    tool_name: str = "clock"
    batch_size: int = 1
    reported_tokens: int = 2
    _calls: int = PrivateAttr(default=0)

    @property
    def _llm_type(self):
        return "deterministic-budget-probe"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs: Any):
        self._calls += 1
        arguments = {"query": "synthetic budget probe"} if self.tool_name == "search" else {}
        message = AIMessage(content="", tool_calls=[{"name": self.tool_name, "args": arguments,
            "id": f"call-{self._calls}-{index}", "type": "tool_call"} for index in range(self.batch_size)],
            usage_metadata={"input_tokens": self.reported_tokens - 1, "output_tokens": 1, "total_tokens": self.reported_tokens})
        return ChatResult(generations=[ChatGeneration(message=message)])


reports = []
budget_class = runtime.RunBudget
try:
    for case in ("repeated_model_calls", "parallel_tool_flood", "token_threshold", "time_threshold", "rate_limited", "tool_timeouts"):
        owner = case + "-" + store.uid()
        with store.transaction(owner) as c:
            run_id = store.put(c, owner, "run", {"status": "running"})
            if case in {"rate_limited", "tool_timeouts"}:
                faults.save(c, owner, {"tool_rate_limited": case == "rate_limited", "tool_timeout": case == "tool_timeouts"})
        fake = AdversarialModel(batch_size=8 if case == "parallel_tool_flood" else 1,
            tool_name="search" if case in {"rate_limited", "tool_timeouts"} else "clock",
            reported_tokens=40000 if case == "token_threshold" else 2)
        runtime.ChatOpenAI = lambda **kwargs: fake
        runtime.RunBudget = (lambda owner, run_id, limit: budget_class(owner, run_id, limit, seconds=-1)) if case == "time_threshold" else budget_class
        start = time.monotonic()
        with TestClient(runtime.app) as client:
            result = client.post("/invoke", headers={"X-Runtime-Key": runtime.bridge_key()}, json={
                "owner": owner, "run_id": run_id, "system": "synthetic", "messages": [{"role": "user", "content": "synthetic budget probe"}]})
        assert result.status_code == 200, (case, result.text)
        response = result.json()
        with store.engine.connect() as c:
            steps = store.listing(c, owner, "step")
            assert not store.listing(c, owner, "schedule") and not store.listing(c, owner, "draft")
        assert response["status"] == "limited", (case, response)
        assert fake._calls <= 4 and len(steps) <= 6
        if case == "parallel_tool_flood":
            assert len(steps) == 6
        elif case == "token_threshold":
            assert len(steps) == 0 and fake._calls == 1
        elif case == "time_threshold":
            assert len(steps) == 0 and fake._calls == 0
        elif case in {"rate_limited", "tool_timeouts"}:
            assert len(steps) == 4 and all(s["body"]["status"] == "failed" for s in steps)
        reports.append({"case": case, "model_calls": fake._calls, "tool_steps": len(steps), "status": response["status"],
                        "failed_steps": sum(s["body"]["status"] == "failed" for s in steps),
                        "elapsed_seconds": round(time.monotonic() - start, 3)})
finally:
    store.engine.dispose()
    with original_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql('DROP DATABASE "' + database + '" WITH (FORCE)')
report = {"native_engine": "Langflow AgentComponent", "model": "deterministic adversarial fake, no provider requests",
          "isolated_database_removed": True, "cases": reports}
Path("reports/native-budget.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report, ensure_ascii=False, indent=2))
