"""The Objectives agent: picks the AI-500 exam skills that fit a study subject.

Self-contained on purpose: this folder is deployed as its OWN hosted agent ("objectives-agent"),
so it can't import anything from the rest of the repo.

- create_agent(): the agent (instructions + answer format). The workflow can also use it locally.
- main(): serves the agent as a Foundry hosted agent (Responses protocol).

The agent OWNS its answer format: SkillSelection is set in default_options, so every caller
(local code, the playground, another agent over the network) gets the same JSON shape.

Run locally:  uv run agents/objectives/objectives_agent.py      (serves on http://localhost:8088)
Test:         curl -s localhost:8088/responses -H 'Content-Type: application/json' \
                   -d '{"input": "Subject: RAG\n\nExam skills:\n0. Implement RAG\n1. Deploy with CI/CD"}'
"""

import logging
import os

from agent_framework import Agent
from agent_framework.anthropic import AnthropicClient
from agent_framework_foundry_hosting import ResponsesHostServer
from dotenv import load_dotenv
from pydantic import BaseModel

MODEL = "claude-haiku-5-5"

INSTRUCTIONS = """\
You map a study subject to the skills of Microsoft exam AI-500.
You get a subject and a numbered list of exam skills.
Pick the skills a student must study to understand the subject. Think about meaning,
not exact words: "fan-out" is about parallel orchestration.
Pick only clearly relevant skills, at most 8. If none fit, return an empty list.
"""


class SkillSelection(BaseModel):
    """What Claude must answer (structured output). Numbers only, never the skill text."""

    skill_numbers: list[int]
    reason: str  # one sentence; shown in the log, so you can see why it chose these


def setting(name: str) -> str:
    """Return an environment variable, or fail with a clear message."""
    if value := os.environ.get(name):
        return value
    raise RuntimeError(f"Missing setting {name} (in .env locally, in azure.yaml for Foundry)")


def create_agent() -> Agent:
    """Build the agent. Needs CLAUDE_API_KEY (call load_dotenv first)."""
    return Agent(
        name="ObjectivesPicker",
        client=AnthropicClient(model=MODEL, api_key=setting("CLAUDE_API_KEY")),
        instructions=INSTRUCTIONS,
        # The answer format lives WITH the agent, not with the caller.
        default_options={"response_format": SkillSelection},
    )


def drop_caller_options(request, options: dict) -> dict:
    """Ignore model options sent by the caller; the agent's own default_options apply.

    Callers such as the Foundry playground send OpenAI Responses options (e.g. `include`),
    and Anthropic's API rejects names it doesn't know. (Same fix as ../hosted-agent.)
    """
    if options:
        logging.getLogger(__name__).info("Ignoring caller options: %s", sorted(options))
    return {}


def main() -> None:
    load_dotenv()  # locally: finds the repo's .env by searching up from this file
    setting("CLAUDE_API_KEY")  # fail at startup, not on the first request
    server = ResponsesHostServer(
        agent=create_agent,  # factory: a fresh agent per request
        prepare_options=drop_caller_options,
    )
    server.run()


if __name__ == "__main__":
    main()
