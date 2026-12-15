"""The Objectives agent: picks the AI-500 exam skills that fit a study subject.

Self-contained on purpose: this folder is deployed as its OWN hosted agent ("objectives-agent"),
so it can't import anything from the rest of the repo.

- create_agent(): the agent (instructions + answer format). The workflow can also use it locally.
- main(): serves the agent as a Foundry hosted agent over A2A (Agent2Agent protocol, v1.0),
  so OTHER AGENTS can call it with their own agent identity (no end user needed).

The agent OWNS its answer format: SkillSelection is set in default_options, so every caller
(local code, the playground, another agent over the network) gets the same JSON shape.

Run locally:  uv run agents/objectives/objectives_agent.py      (serves on http://localhost:8088)
Card:         curl -s localhost:8088/a2a/.well-known/agent-card.json
Test:         curl -s localhost:8088/a2a -H 'Content-Type: application/json' -H 'A2A-Version: 1.0' -d \
  '{"jsonrpc":"2.0","id":1,"method":"SendMessage","params":{"message":{"messageId":"m1","role":"ROLE_USER",
    "parts":[{"text":"Subject: RAG\n\nExam skills:\n0. Implement RAG\n1. Deploy with CI/CD"}]}}}'
"""

import os

from agent_framework import Agent
from agent_framework.anthropic import AnthropicClient
from a2a.helpers.proto_helpers import new_text_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from azure.ai.agentserver.a2a import A2AAgentServerHost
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


class ObjectivesExecutor(AgentExecutor):
    """The bridge between A2A and our Agent Framework agent.

    A2A delivers a message; we run the agent on its text and answer with ONE message.
    (A2A also supports long-running "tasks"; a single reply message is the simplest form.)
    """

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        response = await create_agent().run(context.get_user_input())  # fresh agent per request
        await event_queue.enqueue_event(new_text_message(response.text, context_id=context.context_id))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("One quick reply per request: nothing to cancel.")


# The agent card: how other agents discover what this agent does. A2A v1.0, JSON-RPC.
# The URL is the local one; in Foundry the platform publishes its own endpoint URL.
CARD = AgentCard(
    name="objectives-agent",
    description="Picks the AI-500 exam skills that match a study subject.",
    version="1.0.0",
    supported_interfaces=[
        AgentInterface(url="http://localhost:8088/a2a", protocol_binding="JSONRPC", protocol_version="1.0")
    ],
    capabilities=AgentCapabilities(),
    default_input_modes=["text/plain"],
    default_output_modes=["text/plain"],
    skills=[
        AgentSkill(
            id="pick-objectives",
            name="Pick exam objectives",
            description="Given a subject and a numbered list of exam skills, returns JSON {skill_numbers, reason}.",
            tags=["ai-500"],
        )
    ],
)


def main() -> None:
    load_dotenv()  # locally: finds the repo's .env by searching up from this file
    setting("CLAUDE_API_KEY")  # fail at startup, not on the first request
    # A2A host instead of the Responses host. Why: the Responses host refuses requests without
    # an end-user ID, and an agent calling with its own identity has none. The A2A host accepts
    # the platform call ID instead (azure/ai/agentserver/a2a/_foundry_task_store.py).
    A2AAgentServerHost(agent_card=CARD, agent_executor=ObjectivesExecutor()).run()


if __name__ == "__main__":
    main()
