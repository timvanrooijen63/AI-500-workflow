"""Study material workflow: all executors, message types and edges. Objectives is real, the rest are dummies.

Shows:
- Executors (classes with an @handler) and edges between them.
- Multi-agent: the Objectives step calls the SEPARATELY DEPLOYED hosted agent "objectives-agent"
  over the network (FoundryAgent, Responses protocol). This workflow has no LLM code of its own.
- Objectives: code reads the exam skills from exame.md, the remote agent picks the
  relevant ones by NUMBER (JSON), and code validates those numbers.
- Sequential steps: Objectives -> Summarizer.
- Fan-out: the summary goes to the Study page AND the Quiz writer at the same time.
- Fan-in: the Publisher waits for both branches and gets a list of their results.

Needs FOUNDRY_PROJECT_ENDPOINT in .env and `az login` (the call to objectives-agent uses your
Azure identity; in Foundry it uses the workflow's managed identity). The dummy steps just build a string,
so you can watch how messages flow. The fake 1-second "work" in the two branches shows that they
run in parallel (total ~1 s, not ~2 s).

Run:  uv run study_material_workflow.py "human-in-the-loop"
      (the subject is optional; without it a default subject is used)
"""

import asyncio
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Never

from agent_framework import (
    Executor,
    Workflow,
    WorkflowBuilder,
    WorkflowContext,
    handler,
    register_checkpoint_type,
)
from agent_framework.foundry import FoundryAgent
from azure.identity.aio import DefaultAzureCredential
from dotenv import load_dotenv
from pydantic import BaseModel

from common import setting

load_dotenv()  # FOUNDRY_PROJECT_ENDPOINT from .env; in Foundry from azure.yaml
START = time.perf_counter()

OBJECTIVES_AGENT = "objectives-agent"  # the `name:` of that service in azure.yaml

# One credential for the whole process: az login locally, managed identity in Foundry.
# It caches tokens, so creating one per run would fetch a new token every time.
CREDENTIAL = DefaultAzureCredential()


def log(step: str, text: str) -> None:
    # Elapsed time makes the parallel branches visible in the output.
    print(f"[{time.perf_counter() - START:4.1f}s] {step:<14} {text}")


# --- The contract with the remote agent. ------------------------------------------
class SkillSelection(BaseModel):
    """The JSON objectives-agent answers with. A COPY of the class in agents/objectives/:

    the two programs are deployed separately and share no code, only this JSON shape
    (like an API contract). Change one side, change the other.
    """

    skill_numbers: list[int]
    reason: str


# --- Messages that travel over the edges. -------------------------------------
@dataclass
class StudyObjectives:
    """What Objectives sends to the Summarizer: a typed object instead of a loose string."""

    subject: str
    skills: list[str]  # matching exam bullets, as "skill group: bullet"


# Checkpoints store messages with pickle, and only rebuild ALLOWLISTED types (loading a pickle
# can run code). The hosted agent checkpoints after every superstep, so every custom message
# type must be registered, or the run fails at superstep 2.
register_checkpoint_type(StudyObjectives)


# --- Step 1: code reads exame.md, the Objectives agent picks, code validates. ---
EXAM_FILE = Path(__file__).parent / "exame.md"  # next to this script, whatever the cwd


def load_exam_skills(path: Path) -> list[str]:
    """All skill bullets under '## Skills measured', each prefixed with its #### heading."""
    skills, group, in_skills = [], "", False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_skills = line == "## Skills measured"
        elif in_skills and line.startswith("#### "):
            group = line.removeprefix("#### ")
        elif in_skills and group and line.startswith("- "):
            skills.append(f"{group}: {line.removeprefix('- ')}")
    return skills


EXAM_SKILLS = load_exam_skills(EXAM_FILE)  # read once at startup, not per run


class Objectives(Executor):
    """A custom executor that CALLS an agent: code before the call, and code after it.

    The agent here is a FoundryAgent: a local stand-in for the remote hosted agent.
    agent.run() looks the same as for a local Agent, but goes over HTTPS.
    """

    def __init__(self, agent: FoundryAgent, id: str):
        super().__init__(id=id)
        self.agent = agent

    @handler
    async def run(self, subject: str, ctx: WorkflowContext[StudyObjectives]) -> None:
        # Before: code builds the prompt. Numbering the skills lets the agent answer with numbers.
        numbered = "\n".join(f"{i}. {skill}" for i, skill in enumerate(EXAM_SKILLS))
        prompt = f"Subject: {subject}\n\nExam skills:\n{numbered}"

        # The remote call. The remote agent owns its answer format, so we don't send one;
        # we only check that the text it returns matches the contract (fails loudly if not).
        response = await self.agent.run(prompt)
        selection = SkillSelection.model_validate_json(response.text)

        # After: code validates. Only numbers that exist count; the text comes from OUR list,
        # so Claude can't reword or invent an exam skill.
        valid = [n for n in dict.fromkeys(selection.skill_numbers) if 0 <= n < len(EXAM_SKILLS)]
        if dropped := set(selection.skill_numbers) - set(valid):
            log("objectives", f"dropped invalid numbers {sorted(dropped)}")
        matches = [EXAM_SKILLS[n] for n in valid]

        log("objectives", f"{subject!r}: {len(matches)} of {len(EXAM_SKILLS)} exam skills picked")
        log("", f"why: {selection.reason}")
        for n in valid:
            log("", f"- [{n}] {EXAM_SKILLS[n]}")
        # WorkflowContext[StudyObjectives]: this executor SENDS a StudyObjectives over its edge.
        await ctx.send_message(StudyObjectives(subject=subject, skills=matches))


# --- Step 2: later uses a Summarizer agent (+ Learn MCP) from summarizer_agent.py. ---
class Summarizer(Executor):
    @handler
    async def run(self, objectives: StudyObjectives, ctx: WorkflowContext[str]) -> None:
        # Input type = what Objectives sends (StudyObjectives), or the edge doesn't match.
        log("summarizer", f"summarizing {len(objectives.skills)} skills")
        await ctx.send_message(f"SUMMARY[{objectives.subject}]")


# --- Step 3a: branch A, later an agent that writes HTML. ---------------------
class StudyPage(Executor):
    @handler
    async def run(self, summary: str, ctx: WorkflowContext[str]) -> None:
        log("study_page", "start")
        await asyncio.sleep(1)  # pretend to work, so the overlap is visible
        log("study_page", "done")
        await ctx.send_message(f"<study page for {summary}>")


# --- Step 3b + 4b: branch B has two steps. ---------------------------------
class QuizWriter(Executor):
    @handler
    async def run(self, summary: str, ctx: WorkflowContext[str]) -> None:
        log("quiz_writer", "start")
        await asyncio.sleep(1)
        log("quiz_writer", "done")
        await ctx.send_message(f"5 questions about {summary}")


class QuizRenderer(Executor):
    @handler
    async def run(self, questions: str, ctx: WorkflowContext[str]) -> None:
        log("quiz_renderer", "rendering")
        await ctx.send_message(f"<quiz: {questions}>")


# --- Step 5: fan-in. Receives a LIST, one item per incoming branch. -----------
class Publisher(Executor):
    # List order follows the sources list in add_fan_in_edges, not who finished first.
    @handler
    async def run(self, results: list[str], ctx: WorkflowContext[Never, str]) -> None:
        log("publisher", f"got {len(results)} results")
        # WorkflowContext[Never, str]: sends nothing on, YIELDS a str as workflow output.
        await ctx.yield_output("Published:\n  - " + "\n  - ".join(results))


def build_workflow(request: object = None) -> Workflow:
    """Factory: build a FRESH workflow (new executors, new agent) on every call.

    Executors are reused for every run of one workflow object, so anything on `self`
    would leak from one run (one user) into the next. A fresh build per run prevents that.
    `request` is unused for now; the Foundry host passes its request here and requires
    the factory to accept one argument.
    """
    # Executor ids show up in logs and traces, so give them readable names.
    # Keep ids and the workflow name STABLE: checkpoints are stored per id.
    remote = FoundryAgent(
        project_endpoint=setting("FOUNDRY_PROJECT_ENDPOINT"),
        agent_name=OBJECTIVES_AGENT,  # hosted agents have no version to pin, only a name
        credential=CREDENTIAL,
        # Hosted agents are only reachable via their own endpoint
        # (.../agents/<name>/endpoint/protocols/openai/responses); allow_preview selects it.
        # Without it Foundry answers 400 "Hosted agents can only be called through the agent endpoint".
        allow_preview=True,
    )
    objectives = Objectives(remote, id="objectives")
    summarizer = Summarizer(id="summarizer")
    study_page = StudyPage(id="study_page")
    quiz_writer = QuizWriter(id="quiz_writer")
    quiz_renderer = QuizRenderer(id="quiz_renderer")
    publisher = Publisher(id="publisher")

    return (
        WorkflowBuilder(start_executor=objectives, name="study-material")
        .add_edge(objectives, summarizer)                          # sequential
        .add_fan_out_edges(summarizer, [study_page, quiz_writer])  # same message to both
        .add_edge(quiz_writer, quiz_renderer)                      # branch B continues
        .add_fan_in_edges([study_page, quiz_renderer], publisher)  # wait for both ends
        .build()  # edge types are checked here, before anything runs
    )


async def main() -> None:
    subject = sys.argv[1] if len(sys.argv) > 1 else "multi-agent orchestration"
    workflow = build_workflow()  # one fresh workflow per run
    result = await workflow.run(subject)
    for output in result.get_outputs():
        print("\n" + output)


if __name__ == "__main__":
    asyncio.run(main())
