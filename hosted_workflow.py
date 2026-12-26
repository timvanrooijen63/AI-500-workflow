r"""Serve the study material workflow as a Foundry hosted agent (Responses protocol).

Shows:
- ResponsesHostServer(workflow=factory, parse_response=...): hosts a native workflow,
  no need to wrap it as an agent first.
- The factory (build_workflow) gives every request a fresh workflow, so users never share state.
- parse_response turns the incoming Responses request into a workflow turn: a NEW run (text)
  or the human's ANSWER to a paused run (function_call_output).
- Tracing across agents: every call to another agent carries our trace ID (traceparent header).

Locally:  uv run hosted_workflow.py         (serves on http://localhost:8088)
Test:     curl -s localhost:8088/responses -H 'Content-Type: application/json' \
               -d '{"input": "human-in-the-loop"}'
The run pauses for the skill review: the output is a function_call named "request_info".
Answer it with a second request (all ids come from the first response):
          curl -s localhost:8088/responses -H 'Content-Type: application/json' -d '{
            "previous_response_id": "<id>", "agent_session_id": "<agent_session_id>",
            "input": [{"type": "function_call_output", "call_id": "<call_id>",
                       "output": "{\"keep\": [0, 2]}"}]}'
In Foundry this file is the entry point (see azure.yaml).
"""

from functools import partial

from agent_framework_foundry_hosting import HostedResponseRequest, ResponsesHostServer, WorkflowTurn
from azure.ai.agentserver.core import configure_observability
from dotenv import load_dotenv

from common import setting
from study_material_workflow import build_workflow


async def to_turn(request: HostedResponseRequest) -> WorkflowTurn[str]:
    """New run or answer? Text is a new subject; a function_call_output answers the review."""
    if any(item.get("type") == "function_call_output" for item in await request.get_input_items()):
        # The host matches the answer to the paused run's checkpoint and rejects unknown ids.
        return WorkflowTurn(responses=await request.get_workflow_responses())
    subject = (await request.get_input_text() or "").strip()
    if not subject:
        raise ValueError("Send a study subject as text, e.g. 'human-in-the-loop'.")
    return WorkflowTurn(input=subject)


def main() -> None:
    load_dotenv()  # locally from .env; in Foundry the settings come from azure.yaml
    setting("FOUNDRY_PROJECT_ENDPOINT")  # fail at startup, not on the first request
    # No CLAUDE_API_KEY here: only objectives-agent talks to Claude.
    server = ResponsesHostServer(
        workflow=build_workflow,  # the factory, NOT build_workflow(): the host calls it per request
        parse_response=to_turn,
        # The host joins the caller's trace by itself, but doesn't pass it on: tracing of outgoing
        # httpx calls is off by default. A2AAgent uses httpx, so without this every agent starts
        # its own trace. Everything else keeps the host's defaults (export to Application Insights).
        configure_observability=partial(
            configure_observability, instrumentation_options={"httpx": {"enabled": True}}
        ),
    )
    server.run()


if __name__ == "__main__":
    main()
