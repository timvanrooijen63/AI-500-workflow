"""Serve the study material workflow as a Foundry hosted agent (Responses protocol).

Shows:
- ResponsesHostServer(workflow=factory, parse_response=...): hosts a native workflow,
  no need to wrap it as an agent first.
- The factory (build_workflow) gives every request a fresh workflow, so users never share state.
- parse_response turns the incoming Responses request into the workflow's start input.

Locally:  uv run hosted_workflow.py         (serves on http://localhost:8088)
Test:     curl -s localhost:8088/responses -H 'Content-Type: application/json' \
               -d '{"input": "human-in-the-loop"}'
In Foundry this file is the entry point (see azure.yaml).
"""

from agent_framework_foundry_hosting import HostedResponseRequest, ResponsesHostServer, WorkflowTurn
from dotenv import load_dotenv

from common import setting
from study_material_workflow import build_workflow


async def to_turn(request: HostedResponseRequest) -> WorkflowTurn[str]:
    """The caller's text is the subject: the start executor (Objectives) accepts a str."""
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
    )
    server.run()


if __name__ == "__main__":
    main()
