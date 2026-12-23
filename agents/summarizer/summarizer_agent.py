"""The Summarizer agent: turns a study subject + exam skills into a structured summary.

Self-contained on purpose: this folder is deployed as its OWN hosted agent ("summarizer-agent"),
so it can't import anything from the rest of the repo.

- create_agent(): the agent (instructions + answer format).
- main(): serves it over A2A, exactly like objectives-agent (see docs/11-a2a-endpoint.html).

The answer is a Summary (JSON), not prose: the study page and the quiz writer both get the
same predictable input. No tools yet, so everything comes from Claude's memory and is NOT
checked against Microsoft Learn. That comes with the MCP step.

Run locally:  uv run agents/summarizer/summarizer_agent.py      (serves on http://localhost:8088)
Test:         curl -s localhost:8088/a2a -H 'Content-Type: application/json' -H 'A2A-Version: 1.0' -d \
  '{"jsonrpc":"2.0","id":1,"method":"SendMessage","params":{"message":{"messageId":"m1","role":"ROLE_USER",
    "parts":[{"text":"Subject: RAG\n\nExam skills:\n- Implement RAG"}]}}}'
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

# The client's default is 1024 output tokens. A longer summary would be cut off mid-JSON,
# and half a JSON object can't be parsed. This is a ceiling, not a target.
MAX_TOKENS = 4096

INSTRUCTIONS = """\
You write study summaries for Microsoft exam AI-500 (multi-agent AI solutions on Azure).
You get a subject and the exam skills it belongs to. Stay within those skills.
- key_concepts: 4 to 8 items, each "Concept: explanation" in one or two plain sentences.
- gotchas: 3 to 5 items, each a mistake or mix-up that an exam question could test.
If you are not sure about a fact, leave it out.
"""


class Summary(BaseModel):
    """What Claude must answer (structured output). The next steps in the workflow build on it.

    No `sources` field yet: without a search tool, Claude would have to make up the links.
    """

    topic: str
    key_concepts: list[str]
    gotchas: list[str]


def setting(name: str) -> str:
    """Return an environment variable, or fail with a clear message."""
    if value := os.environ.get(name):
        return value
    raise RuntimeError(f"Missing setting {name} (in .env locally, in azure.yaml for Foundry)")


def create_agent() -> Agent:
    """Build the agent. Needs CLAUDE_API_KEY (call load_dotenv first)."""
    return Agent(
        name="Summarizer",
        client=AnthropicClient(model=MODEL, api_key=setting("CLAUDE_API_KEY")),
        instructions=INSTRUCTIONS,
        default_options={"response_format": Summary, "max_tokens": MAX_TOKENS},
    )


class SummarizerExecutor(AgentExecutor):
    """The bridge between A2A and our Agent Framework agent: one message in, one message out."""

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        response = await create_agent().run(context.get_user_input())  # fresh agent per request
        await event_queue.enqueue_event(new_text_message(response.text, context_id=context.context_id))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("One reply per request: nothing to cancel.")


# The agent card. The URL is the local one; in Foundry the platform publishes its own.
CARD = AgentCard(
    name="summarizer-agent",
    description="Summarizes a study subject for exam AI-500.",
    version="1.0.0",
    supported_interfaces=[
        AgentInterface(url="http://localhost:8088/a2a", protocol_binding="JSONRPC", protocol_version="1.0")
    ],
    capabilities=AgentCapabilities(),
    default_input_modes=["text/plain"],
    default_output_modes=["text/plain"],
    skills=[
        AgentSkill(
            id="summarize-subject",
            name="Summarize a study subject",
            description="Given a subject and exam skills, returns JSON {topic, key_concepts, gotchas}.",
            tags=["ai-500"],
        )
    ],
)


def main() -> None:
    load_dotenv()  # locally: finds the repo's .env by searching up from this file
    setting("CLAUDE_API_KEY")  # fail at startup, not on the first request
    A2AAgentServerHost(agent_card=CARD, agent_executor=SummarizerExecutor()).run()


if __name__ == "__main__":
    main()
