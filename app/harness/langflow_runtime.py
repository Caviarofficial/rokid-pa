"""Private sidecar reusing Langflow's native AgentComponent and LangGraph loop."""
import os
import json
import secrets
import time
import httpx
from pathlib import Path
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel
from langchain_core.tools import StructuredTool
from langchain_core.callbacks import BaseCallbackHandler
from langchain_openai import ChatOpenAI
from lfx.components.models_and_agents.agent import AgentComponent
from langgraph.errors import GraphRecursionError
from app.domain import store
from app.harness import tools
from app.settings import model_key, model_request_options
from app.harness.chat_style import STYLE_VERSION, with_chat_style
from app.harness.reliability import RequestBudget, ModelTransport


def bridge_key():
    path = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa")) / "keys/runtime.key"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(descriptor, "w") as file:
            file.write(secrets.token_urlsafe(32))
    return path.read_text()


class Invocation(BaseModel):
    owner: str
    run_id: str
    system: str
    messages: list[dict]


bridge_key()
app = FastAPI(title="Private Langflow execution bridge", docs_url=None, redoc_url=None)


class RunBudget(BaseCallbackHandler):
    """Stop further calls after the usage threshold; each response is separately capped."""
    raise_error = True

    def __init__(self, owner, run_id, limit, seconds=90):
        self.owner, self.run_id, self.limit = owner, run_id, limit
        self.started, self.seconds, self.tokens, self.primary_tokens = time.monotonic(), seconds, 0, 0

    def on_chat_model_start(self, serialized, messages, **kwargs):
        if self.tokens >= self.limit or time.monotonic() - self.started > self.seconds:
            raise ValueError("run_budget_exhausted")
        with store.engine.connect() as connection:
            row = store.get(connection, self.owner, self.run_id, "run")
            if not row or row["body"]["status"] != "running":
                raise ValueError("run_cancelled")

    def on_llm_end(self, response, **kwargs):
        for generation in response.generations:
            for item in generation:
                usage = getattr(getattr(item, "message", None), "usage_metadata", None) or {}
                self.tokens += usage.get("total_tokens", 0)
                self.primary_tokens += usage.get("total_tokens", 0)
        with store.transaction(self.owner) as connection:
            row = store.get(connection, self.owner, self.run_id, "run")
            if row and row["body"]["status"] == "running":
                store.update(connection, row, {**row["body"], "observed_tokens": self.tokens})


@app.get("/health")
def health():
    return {"status": "ok", "engine": "Langflow AgentComponent", "conversation_style": STYLE_VERSION}


@app.post("/invoke")
def invoke(body: Invocation, x_runtime_key: str = Header(default="")):
    if not secrets.compare_digest(x_runtime_key.encode(), bridge_key().encode()):
        raise HTTPException(401)
    with store.engine.connect() as c:
        record = store.get(c, body.owner, body.run_id, "run")
        if not record or record["body"]["status"] != "running":
            raise HTTPException(409, "inactive run")
    definition = json.loads((Path(__file__).resolve().parents[2] / "flows/personal-agent.json").read_text())
    count = 0
    budget = RunBudget(body.owner, body.run_id, definition.get("reported_token_budget", 32768))

    def registered(name):
        def execute(**arguments):
            nonlocal count
            count += 1
            if count > definition["max_tool_calls"]:
                raise ValueError("tool budget exhausted")
            if time.monotonic() - budget.started > budget.seconds or budget.tokens >= budget.limit:
                raise ValueError("run budget exhausted")
            with store.engine.connect() as c:
                current = store.get(c, body.owner, body.run_id, "run")
                if current["body"]["status"] != "running":
                    raise ValueError("run cancelled")
            started = time.monotonic()
            try:
                result = tools.execute(body.owner, body.run_id, name, arguments)
            except (ValueError, HTTPException, httpx.HTTPError) as error:
                result = {"error": getattr(error, "detail", type(error).__name__)}
            query_usage = result.get("usage", {}) if isinstance(result, dict) else {}
            budget.tokens += query_usage.get("total_tokens", 0)
            with store.transaction(body.owner) as c:
                evidence = {key: result[key] for key in
                    ("mode", "source", "provider", "minutes", "queried_at", "valid_until", "source_note", "traffic", "attribution", "error")
                    if isinstance(result, dict) and key in result}
                store.put(c, body.owner, "step", {"run_id": body.run_id, "tool": name,
                    "status": "failed" if isinstance(result, dict) and "error" in result else "completed",
                    "elapsed_ms": round((time.monotonic() - started) * 1000), "evidence": evidence,
                    "sources": tools.search_sources(name, result),
                    "query_usage": {k: v for k, v in query_usage.items() if isinstance(v, (int, float))}})
            return result
        return execute

    registered_tools = [StructuredTool.from_function(registered(name), name=name,
                        description=description, args_schema=schema)
                        for name, (schema, description) in tools.TOOLS.items() if name in definition["tools"]]
    requests = RequestBudget(check=lambda: budget.on_chat_model_start(None, None))
    http_client = httpx.Client(transport=ModelTransport(requests))
    model = ChatOpenAI(model=os.environ["MODEL_NAME"], base_url=os.environ["MODEL_BASE_URL"],
                       api_key=model_key(), temperature=0.2, timeout=25, max_retries=0,
                       http_client=http_client, extra_body=model_request_options() or None,
                       max_tokens=definition.get("max_output_tokens", 2048))
    component = AgentComponent()
    prompt = with_chat_style(definition["system_prompt"])
    if record["body"].get("continued_from"):
        prompt += "\n本轮继续先前未完成的请求，先查 drafts_read 和 calendar_read 核对已有成果，避免重复生成或保存。"
    component.set(model=model, tools=registered_tools, system_prompt=prompt,
                  max_iterations=definition["max_model_calls"], handle_parsing_errors=True, add_current_date_tool=False)
    graph = component.create_agent_runnable(allow_interrupts=False)
    try:
        result = graph.invoke({"messages": [m for m in body.messages if m["role"] != "system"]},
                              config={"recursion_limit": component._compute_recursion_limit(), "callbacks": [budget]})
        answer = result["messages"][-1].content
        if not isinstance(answer, str):
            answer = str(answer)
        usage = {}
        for message in result["messages"]:
            for key, value in (getattr(message, "usage_metadata", None) or {}).items():
                if isinstance(value, (int, float)):
                    usage[key] = usage.get(key, 0) + value
        limited = answer.startswith("Model call limits exceeded:")
        if limited:
            answer = "已到本轮处理上限，请查看任务步骤与待确认事项，可继续尝试。"
        return {"answer": answer, "status": "limited" if limited else "completed", "steps": min(count, 6), "usage": usage,
                "engine": "Langflow AgentComponent"}
    except Exception as error:
        if isinstance(error, GraphRecursionError) or (isinstance(error, ValueError) and str(error) in {
                "run_budget_exhausted", "run budget exhausted", "tool budget exhausted"}):
            return {"answer": "已到本轮处理上限，请查看任务步骤与待确认事项，可继续尝试。",
                    "status": "limited", "steps": min(count, 6), "usage": {"total_tokens": budget.primary_tokens}}
        # Persist only allowlisted diagnostics, never exception text/request bodies.
        chain = []
        current = error
        for _ in range(4):
            if current is None:
                break
            chain.append(type(current).__name__)
            current = current.__cause__ or current.__context__
        with store.transaction(body.owner) as c:
            row = store.get(c, body.owner, body.run_id, "run")
            if row and row["body"]["status"] == "running":
                store.update(c, row, {**row["body"], "execution_error": {
                    "layer": "native_agent", "types": chain,
                    "http_status": getattr(error, "status_code", None)}})
        # Do not expose provider request objects or tool arguments in HTTP error details.
        raise HTTPException(502, "agent_execution_failed")
    finally:
        http_client.close()
        with store.transaction(body.owner) as c:
            row = store.get(c, body.owner, body.run_id, "run")
            if row and row["body"]["status"] == "running":
                store.update(c, row, {**row["body"], "model_http": {
                    "attempts": len(requests.events), "retried": requests.retried,
                    "events": requests.events}})


class Ticket(BaseModel):
    ticket: str


@app.post("/invoke-ticket")
def invoke_ticket(body: Ticket, x_runtime_key: str = Header(default="")):
    if not secrets.compare_digest(x_runtime_key.encode(), bridge_key().encode()):
        raise HTTPException(401)
    from app.domain import invocations
    record, payload = invocations.claim(body.ticket)
    if payload is not None:
        try:
            result = invoke(Invocation.model_validate(payload), x_runtime_key)
        except Exception:
            invocations.finish(record)
            raise
        invocations.finish(record, result)
    return {"ticket": body.ticket, "status": "completed"}


@app.post("/transcribe")
async def transcribe(request: Request, x_runtime_key: str = Header(default="")):
    if not secrets.compare_digest(x_runtime_key.encode(), bridge_key().encode()):
        raise HTTPException(401)
    from app.domain.audio import validate
    from app.adapters.local_speech import recognize
    import asyncio
    data = await request.body()
    validate(data)
    try:
        return await asyncio.to_thread(recognize, data)
    except FileNotFoundError:
        raise HTTPException(503, "local_speech_model_missing")
    except Exception:
        raise HTTPException(503, "speech_recognition_failed")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8788)
