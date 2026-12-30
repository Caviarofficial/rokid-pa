"""Probe upstream Langflow Agent component with an actual compatible model."""
import json
from pathlib import Path
from langchain_openai import ChatOpenAI
from langchain_core.tools import StructuredTool
from lfx.components.models_and_agents.agent import AgentComponent
from app.settings import load_local, model_key
import os

load_local()
model = ChatOpenAI(model=os.environ["MODEL_NAME"], base_url=os.environ["MODEL_BASE_URL"],
                   api_key=model_key(), temperature=0.2)
tool = StructuredTool.from_function(lambda: "2026-12-11T12:00:00+08:00 (synthetic)", name="clock",
                                   description="Read synthetic test time.")
component = AgentComponent()
component.set(model=model, tools=[tool], system_prompt="Call clock, then respond briefly.",
              max_iterations=4, handle_parsing_errors=True, add_current_date_tool=False)
agent = component.create_agent_runnable(allow_interrupts=False)
result = agent.invoke({"messages": [{"role": "user", "content": "请调用clock查询测试时间。"}]})
report = {"status": "passed", "engine": "Langflow AgentComponent",
          "tool_messages": sum(getattr(m, "type", None) == "tool" for m in result["messages"]),
          "reply": result["messages"][-1].content}
Path("reports/langflow-agent-probe.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report, ensure_ascii=False))
