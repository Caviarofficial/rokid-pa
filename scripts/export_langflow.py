from pathlib import Path
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.graph import Graph
from app.components.native_agent import PersonalAgentComponent

input_node = ChatInput()
input_node.set(should_store_message=False)
agent = PersonalAgentComponent()
output_node = ChatOutput()
output_node.set(should_store_message=False)
agent.set(input_value=input_node.message_response)
output_node.set(input_value=agent.respond)
graph = Graph(start=input_node, end=output_node)
path = Path("flows/personal-agent.langflow.json")
path.write_text(graph.dumps(name="Personal Agent Harness", description=
    "Private server-side flow. Input requires an authenticated task owner and running task id.",
    endpoint_name="personal-agent-harness"))
print("Exported", path)
