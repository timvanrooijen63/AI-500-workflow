"""Study material workflow: all executors, message types and edges.

Everything is real, except the Study page (its agent exists, but isn't connected yet).

Shows:
- Executors (classes with an @handler) and edges between them.
- Multi-agent: Objectives, Summarizer, Quiz writer and Quiz checker each call a SEPARATELY
  DEPLOYED hosted agent ("objectives-agent", ...) over the network (A2AAgent, A2A protocol).
  This workflow has no LLM code of its own.
- Objectives: code reads the exam skills from exame.md, the remote agent picks the
  relevant ones by NUMBER (JSON), and code validates those numbers.
- Summarizer: sends the subject + skills to the remote agent and gets a typed Summary back.
- Human-in-the-loop: SkillReview pauses EVERY run until a person says which skills to keep.
- Sequential steps: Objectives -> SkillReview -> Summarizer.
- Fan-out: the summary goes to the Study page AND the Quiz writer at the same time.
- Loop (maker-checker): the Quiz checker sends a bad quiz back to the Quiz writer, 3 attempts at most.
  The checking agent doesn't see the answer key; code compares its answers with the key.
- Fan-in: the Publisher waits for both branches and gets a list of their results.
- Intermediate output: the Summarizer also shows its Summary to the caller, before the run is done.

Needs FOUNDRY_PROJECT_ENDPOINT in .env and `az login` (the calls to the agents use your
Azure identity; in Foundry they use the workflow's own agent identity).
Optional OBJECTIVES_A2A_URL / SUMMARIZER_A2A_URL / QUIZ_WRITER_A2A_URL / QUIZ_CHECKER_A2A_URL
override where an agent lives, e.g. a local copy (PORT picks another port than 8088):
      PORT=8091 uv run agents/quiz_writer/quiz_writer_agent.py
      QUIZ_WRITER_A2A_URL=http://localhost:8091/a2a uv run study_material_workflow.py rag

Run:  uv run study_material_workflow.py "human-in-the-loop"
      (the subject is optional; without it a default subject is used)
      The run pauses for your review: Enter = keep all, "0,2" = keep those, "none" = stop.
      Every step is saved in .checkpoints/, so you can stop (Ctrl+C) and continue later:
      uv run study_material_workflow.py --resume        (from the newest checkpoint)
      uv run study_material_workflow.py --resume <id>   (from an earlier one)
"""

import asyncio
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Never

from agent_framework import (
    Case,
    Default,
    Executor,
    FileCheckpointStorage,
    Workflow,
    WorkflowBuilder,
    WorkflowContext,
    handler,
    register_checkpoint_type,
    response_handler,
)
import httpx
from agent_framework.a2a import A2AAgent
from azure.identity.aio import DefaultAzureCredential
from dotenv import load_dotenv
from pydantic import BaseModel

from common import setting

load_dotenv()  # FOUNDRY_PROJECT_ENDPOINT from .env; in Foundry from azure.yaml
START = time.perf_counter()

# The `name:` of each agent's service in azure.yaml.
OBJECTIVES_AGENT = "objectives-agent"
SUMMARIZER_AGENT = "summarizer-agent"
QUIZ_WRITER_AGENT = "quiz-writer-agent"
QUIZ_CHECKER_AGENT = "quiz-checker-agent"

# One credential for the whole process: az login locally, managed identity in Foundry.
# It caches tokens, so creating one per run would fetch a new token every time.
CREDENTIAL = DefaultAzureCredential()


class EntraAuth(httpx.Auth):
    """Puts a fresh Entra token on every request to a remote agent.

    A2A in Foundry only accepts Entra ID (no keys). The audience is Foundry itself
    (https://ai.azure.com). The credential caches the token and renews it when needed.
    """

    async def async_auth_flow(self, request: httpx.Request):
        token = await CREDENTIAL.get_token("https://ai.azure.com/.default")
        request.headers["Authorization"] = f"Bearer {token.token}"
        yield request


def agent_url(name: str, override: str) -> str:
    """Where an agent's A2A door is: the agent's endpoint, protocol a2a."""
    if url := os.environ.get(override):  # e.g. a local copy for testing
        return url
    project = setting("FOUNDRY_PROJECT_ENDPOINT")
    # Exactly the URL in Foundry's agent card (.../a2a/agentCard/v1.0): NO ?api-version.
    # With ?api-version=v1 Foundry answers 404.
    return f"{project}/agents/{name}/endpoint/protocols/a2a"


def remote_agent(name: str, override: str) -> A2AAgent:
    """A local stand-in for a remote agent. We give the URL, not an agent card: Foundry's card
    lists the platform's own address, and the URL is all the client needs."""
    return A2AAgent(
        name=name,
        url=agent_url(name, override),
        http_client=httpx.AsyncClient(auth=EntraAuth(), timeout=120),  # Haiku needs a few seconds
    )


def log(step: str, text: str) -> None:
    # Elapsed time makes the parallel branches visible in the output.
    # flush=True: in a container stdout is not a terminal, so Python buffers prints and a
    # failing run can lose them. Flushing makes each line show up in `azd ai agent monitor`.
    print(f"[{time.perf_counter() - START:4.1f}s] {step:<14} {text}", flush=True)


# --- The contracts with the remote agents. ----------------------------------------
class SkillSelection(BaseModel):
    """The JSON objectives-agent answers with. A COPY of the class in agents/objectives/:

    the two programs are deployed separately and share no code, only this JSON shape
    (like an API contract). Change one side, change the other.
    """

    skill_numbers: list[int]
    reason: str


class Summary(BaseModel):
    """The JSON summarizer-agent answers with (COPY of the class in agents/summarizer/).

    Also the message the Summarizer sends to both branches, so it is registered below.
    """

    topic: str
    key_concepts: list[str]
    gotchas: list[str]
    sources: list[str]  # Microsoft Learn pages; the agent checked that its search returned them


class QuizQuestion(BaseModel):
    """One question from quiz-writer-agent (COPY of the class in agents/quiz_writer/)."""

    question: str
    options: list[str]
    correct_index: int  # position in options, starting at 0
    explanation: str


class Quiz(BaseModel):
    """The JSON quiz-writer-agent answers with."""

    questions: list[QuizQuestion]


class CheckedQuestion(BaseModel):
    """One answer from quiz-checker-agent (COPY of the class in agents/quiz_checker/)."""

    question: int  # starting at 1
    reason: str
    correct_options: list[int]  # ALL options it finds correct; a good question has exactly one


class QuizAnswers(BaseModel):
    """The JSON quiz-checker-agent answers with."""

    answers: list[CheckedQuestion]


# --- Messages that travel over the edges. -------------------------------------
@dataclass
class StudyObjectives:
    """What Objectives sends to SkillReview, and SkillReview (after the human) to the Summarizer."""

    subject: str
    skills: list[str]  # matching exam bullets, as "skill group: bullet"


class ReviewDecision(BaseModel):
    """The human's answer. Numbers are positions in StudyObjectives.skills, starting at 0."""

    keep: list[int]  # empty = stop the run


@dataclass
class QuizDraft:
    """What the Quiz writer sends to the checker."""

    summary: Summary  # travels along, because a rewrite needs it again
    questions: list[QuizQuestion]
    attempt: int  # in the message, not on `self`: so it's in every checkpoint


@dataclass
class QuizReview:
    """The checker's verdict. Goes BACK to the writer, or on to the renderer."""

    draft: QuizDraft
    problems: list[str]  # empty = approved


# Checkpoints store messages with pickle, and only rebuild ALLOWLISTED types (loading a pickle
# can run code). The hosted agent checkpoints after every superstep, so every custom message
# type must be registered, or the run fails at superstep 2.
register_checkpoint_type(StudyObjectives)
register_checkpoint_type(ReviewDecision)
register_checkpoint_type(Summary)
register_checkpoint_type(QuizQuestion)  # travels inside QuizDraft
register_checkpoint_type(QuizDraft)
register_checkpoint_type(QuizReview)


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

    The agent here is an A2AAgent: a local stand-in for the remote hosted agent.
    agent.run() looks the same as for a local Agent, but sends an A2A message over HTTPS.
    """

    def __init__(self, agent: A2AAgent, id: str):
        super().__init__(id=id)
        self.agent = agent

    @handler
    async def run(self, subject: str, ctx: WorkflowContext[StudyObjectives]) -> None:
        # Before: code builds the prompt. Numbering the skills lets the agent answer with numbers.
        numbered = "\n".join(f"{i}. {skill}" for i, skill in enumerate(EXAM_SKILLS))
        prompt = f"Subject: {subject}\n\nExam skills:\n{numbered}"

        # The remote call. The remote agent owns its answer format, so we don't send one;
        # we only check that the text it returns matches the contract (fails loudly if not).
        # Over A2A our workflow calls with its OWN agent identity; no end user is needed.
        response = await self.agent.run(prompt)
        if not response.text:
            # Fail with a clear message instead of a confusing ValidationError below.
            # print() first: the hosting layer logs only the exception's CLASS name.
            problem = f"{OBJECTIVES_AGENT} returned no output over A2A"
            log("objectives", problem)
            raise RuntimeError(problem)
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


# --- Step 1b: a human checks the agent's choice before we spend more tokens on it. ---
class SkillReview(Executor):
    """Human-in-the-loop. Two methods, because the run STOPS between question and answer:

    `ask` ends after asking; `on_decision` starts when the answer comes in, maybe hours later.
    """

    @handler
    async def ask(self, objectives: StudyObjectives, ctx: WorkflowContext) -> None:
        log("skill_review", "waiting for a human")
        # Doesn't wait here! It emits a request_info event; the run then goes idle.
        await ctx.request_info(objectives, ReviewDecision)

    @response_handler
    async def on_decision(
        self, objectives: StudyObjectives, decision: ReviewDecision, ctx: WorkflowContext[StudyObjectives, str]
    ) -> None:
        # The framework hands back the original question, so we keep nothing on `self`.
        if any(not 0 <= n < len(objectives.skills) for n in decision.keep):
            # People make typos too. Ask again instead of guessing what they meant.
            log("skill_review", f"unknown number in {decision.keep}, asking again")
            await ctx.request_info(objectives, ReviewDecision)
            return
        if not decision.keep:
            log("skill_review", "stopped by the human")
            await ctx.yield_output("Stopped: no skills were approved.")  # no message sent = nothing runs after this
            return
        kept = [objectives.skills[n] for n in dict.fromkeys(decision.keep)]  # dict.fromkeys: no doubles
        log("skill_review", f"human kept {len(kept)} of {len(objectives.skills)} skills")
        await ctx.send_message(StudyObjectives(subject=objectives.subject, skills=kept))


# --- Step 2: calls the remote summarizer agent (which searches Microsoft Learn). ---
class Summarizer(Executor):
    """Translates between the workflow (typed messages) and the agent (text in, JSON out)."""

    def __init__(self, agent: A2AAgent, id: str):
        super().__init__(id=id)
        self.agent = agent

    @handler
    async def run(self, objectives: StudyObjectives, ctx: WorkflowContext[Summary, Summary]) -> None:
        # Input type = what SkillReview sends (StudyObjectives), or the edge doesn't match.
        log("summarizer", f"summarizing {len(objectives.skills)} skills")
        skills = "\n".join(f"- {skill}" for skill in objectives.skills)
        response = await self.agent.run(f"Subject: {objectives.subject}\n\nExam skills:\n{skills}")
        if not response.text:
            problem = f"{SUMMARIZER_AGENT} returned no output over A2A"
            log("summarizer", problem)
            raise RuntimeError(problem)

        # Text -> typed object. Wrong or cut-off JSON fails HERE, not two steps later.
        summary = Summary.model_validate_json(response.text)
        log("summarizer", f"{len(summary.key_concepts)} concepts, {len(summary.gotchas)} gotchas, {len(summary.sources)} sources")
        for url in summary.sources:
            log("", f"- {url}")
        # Two different doors: yield_output goes to the CALLER (a streaming client sees it as soon
        # as this superstep is done), send_message goes to the NEXT executors.
        await ctx.yield_output(summary)
        await ctx.send_message(summary)


# --- Step 3a: branch A, later an agent that writes HTML. ---------------------
class StudyPage(Executor):
    @handler
    async def run(self, summary: Summary, ctx: WorkflowContext[str]) -> None:
        log("study_page", "start")
        await asyncio.sleep(1)  # pretend to work, so the overlap is visible
        log("study_page", "done")
        await ctx.send_message(f"<study page for {summary.topic}: {len(summary.key_concepts)} concepts>")


# --- Step 3b + 4b: branch B. Writer and checker form a loop, then the renderer. ---
MAX_QUIZ_ATTEMPTS = 3  # loop control: every round costs two agent calls
QUIZ_SIZE = 5
OPTIONS = "ABCD"


class QuizWriter(Executor):
    """The maker. Two handlers: the message TYPE decides which one runs."""

    def __init__(self, agent: A2AAgent, id: str):
        super().__init__(id=id)
        self.agent = agent

    @handler
    async def write(self, summary: Summary, ctx: WorkflowContext[QuizDraft]) -> None:
        log("quiz_writer", "attempt 1")
        questions = await self.ask_agent(f"Summary:\n{summary_text(summary)}")
        await ctx.send_message(QuizDraft(summary=summary, questions=questions, attempt=1))

    @handler
    async def rewrite(self, review: QuizReview, ctx: WorkflowContext[QuizDraft]) -> None:
        draft = review.draft
        log("quiz_writer", f"attempt {draft.attempt + 1}, fixing {len(review.problems)} problem(s)")
        # The agent remembers nothing between calls, so send everything: summary, old quiz, feedback.
        questions = await self.ask_agent(
            f"Summary:\n{summary_text(draft.summary)}\n\n"
            f"Your previous quiz:\n{Quiz(questions=draft.questions).model_dump_json()}\n\n"
            "Problems to fix (question and option numbers as the checker saw them: "
            "questions start at 1, options at 0):\n" + "\n".join(f"- {p}" for p in review.problems)
        )
        await ctx.send_message(QuizDraft(summary=draft.summary, questions=questions, attempt=draft.attempt + 1))

    async def ask_agent(self, prompt: str) -> list[QuizQuestion]:
        response = await self.agent.run(prompt)
        if not response.text:
            problem = f"{QUIZ_WRITER_AGENT} returned no output over A2A"
            log("quiz_writer", problem)
            raise RuntimeError(problem)
        return Quiz.model_validate_json(response.text).questions


class QuizChecker(Executor):
    """The checker. Finds problems; the edge below decides where the review goes."""

    def __init__(self, agent: A2AAgent, id: str):
        super().__init__(id=id)
        self.agent = agent

    @handler
    async def run(self, draft: QuizDraft, ctx: WorkflowContext[QuizReview]) -> None:
        # Code first: it's free. A quiz with the wrong shape isn't worth an agent call.
        problems = shape_problems(draft.questions) or await self.answer_problems(draft)
        log("quiz_checker", f"attempt {draft.attempt}: {'rejected' if problems else 'approved'}")
        for problem in problems:
            log("", f"- {problem}")
        await ctx.send_message(QuizReview(draft=draft, problems=problems))

    async def answer_problems(self, draft: QuizDraft) -> list[str]:
        """Let the agent take the quiz without the answer key, then compare in code."""
        quiz = "\n\n".join(
            f"Question {number}: {q.question}\n" + "\n".join(f"  {i}. {o}" for i, o in enumerate(q.options))
            for number, q in enumerate(draft.questions, start=1)
        )  # no correct_index and no explanation: both would give the answer away
        response = await self.agent.run(f"Summary:\n{summary_text(draft.summary)}\n\n{quiz}")
        if not response.text:
            problem = f"{QUIZ_CHECKER_AGENT} returned no output over A2A"
            log("quiz_checker", problem)
            raise RuntimeError(problem)
        answers = {a.question: a for a in QuizAnswers.model_validate_json(response.text).answers}
        return compare_with_key(draft.questions, answers)


def summary_text(summary: Summary) -> str:
    """The summary as JSON, without the links: neither quiz agent can open them."""
    return summary.model_dump_json(exclude={"sources"})


def shape_problems(questions: list[QuizQuestion]) -> list[str]:
    """What code can check by itself. JSON output guarantees the fields, not how many there are."""
    problems = []
    if len(questions) != QUIZ_SIZE:
        problems.append(f"The quiz has {len(questions)} questions, it must have {QUIZ_SIZE}.")
    for number, q in enumerate(questions, start=1):
        if len(q.options) != len(OPTIONS):
            problems.append(f"Question {number}: has {len(q.options)} options, it must have {len(OPTIONS)}.")
        if len({option.strip().lower() for option in q.options}) != len(q.options):
            problems.append(f"Question {number}: two options are the same.")
        if not 0 <= q.correct_index < len(q.options):
            problems.append(f"Question {number}: correct_index {q.correct_index} does not exist.")
    return problems


def compare_with_key(questions: list[QuizQuestion], answers: dict[int, CheckedQuestion]) -> list[str]:
    """A question is fine only if the checker found exactly one correct option: the one in the key."""
    problems = []
    for number, q in enumerate(questions, start=1):
        answer = answers.get(number)
        if answer is None:  # not checked is not the same as approved
            problems.append(f"Question {number}: the checker gave no answer.")
        elif set(answer.correct_options) != {q.correct_index}:
            problems.append(
                f"Question {number}: the key says option {q.correct_index}, "
                f"the checker found {sorted(set(answer.correct_options)) or 'no correct option'}. {answer.reason}"
            )
    return problems


def needs_rewrite(review: QuizReview) -> bool:
    """The condition on the way back: rejected AND attempts left."""
    return bool(review.problems) and review.draft.attempt < MAX_QUIZ_ATTEMPTS


class QuizRenderer(Executor):
    """Quiz -> readable text, by code: no tokens, and the same layout every time."""

    @handler
    async def run(self, review: QuizReview, ctx: WorkflowContext[str]) -> None:
        log("quiz_renderer", "rendering")
        lines = [f"QUIZ: {review.draft.summary.topic}"]
        if review.problems:  # out of attempts: publish anyway, but show the doubt
            lines += ["", "WARNING: the checker did not approve this quiz (options count from 0):"]
            lines += [f"- {problem}" for problem in review.problems]
        key = ["", "ANSWERS"]  # apart from the questions, so you can try the quiz first
        for number, q in enumerate(review.draft.questions, start=1):
            lines += ["", f"{number}. {q.question}"]
            lines += [f"   {letter(i)}. {option}" for i, option in enumerate(q.options)]
            key.append(f"{number}. {letter(q.correct_index)}: {q.explanation}")
        await ctx.send_message("\n".join(lines + key))


def letter(index: int) -> str:
    # An unapproved quiz can still have a wrong shape, so an index may not exist.
    return OPTIONS[index] if 0 <= index < len(OPTIONS) else "?"


# --- Step 5: fan-in. Receives a LIST, one item per incoming branch. -----------
class Publisher(Executor):
    # List order follows the sources list in add_fan_in_edges, not who finished first.
    @handler
    async def run(self, results: list[str], ctx: WorkflowContext[Never, str]) -> None:
        log("publisher", f"got {len(results)} results")
        # WorkflowContext[Never, str]: sends nothing on, YIELDS a str as workflow output.
        await ctx.yield_output("Published:\n\n" + "\n\n".join(results))


def build_workflow(request: object = None) -> Workflow:
    """Factory: build a FRESH workflow (new executors, new agent) on every call.

    Executors are reused for every run of one workflow object, so anything on `self`
    would leak from one run (one user) into the next. A fresh build per run prevents that.
    `request` is unused for now; the Foundry host passes its request here and requires
    the factory to accept one argument.
    """
    # Executor ids show up in logs and traces, so give them readable names.
    # Keep ids and the workflow name STABLE: checkpoints are stored per id.
    objectives = Objectives(remote_agent(OBJECTIVES_AGENT, "OBJECTIVES_A2A_URL"), id="objectives")
    skill_review = SkillReview(id="skill_review")
    summarizer = Summarizer(remote_agent(SUMMARIZER_AGENT, "SUMMARIZER_A2A_URL"), id="summarizer")
    study_page = StudyPage(id="study_page")
    quiz_writer = QuizWriter(remote_agent(QUIZ_WRITER_AGENT, "QUIZ_WRITER_A2A_URL"), id="quiz_writer")
    quiz_checker = QuizChecker(remote_agent(QUIZ_CHECKER_AGENT, "QUIZ_CHECKER_A2A_URL"), id="quiz_checker")
    quiz_renderer = QuizRenderer(id="quiz_renderer")
    publisher = Publisher(id="publisher")

    return (
        WorkflowBuilder(
            start_executor=objectives,
            name="study-material",
            # Final results. skill_review is here for its "Stopped" message: once you choose
            # outputs yourself, the yields of every executor you don't list are hidden.
            output_from=[publisher, skill_review],
            intermediate_output_from=[summarizer],  # progress for the caller, not the end result
        )
        .add_edge(objectives, skill_review)                        # sequential
        .add_edge(skill_review, summarizer)                        # only after the human's answer
        .add_fan_out_edges(summarizer, [study_page, quiz_writer])  # same message to both
        .add_edge(quiz_writer, quiz_checker)                       # branch B continues
        .add_switch_case_edge_group(                               # if/else: exactly one target
            quiz_checker,
            [
                Case(condition=needs_rewrite, target=quiz_writer),  # back: this makes it a loop
                Default(target=quiz_renderer),                      # approved, or out of attempts
            ],
        )
        .add_fan_in_edges([study_page, quiz_renderer], publisher)  # wait for both ends
        .build()  # edge types are checked here, before anything runs
    )


def ask_in_terminal(objectives: StudyObjectives) -> ReviewDecision:
    """The human's side when you run this script. Hosted, the caller plays this role."""
    print(f"\nReview the skills for {objectives.subject!r}:")
    for i, skill in enumerate(objectives.skills):
        print(f"  {i}. {skill}")
    while True:
        answer = input("Keep which? (Enter = all, e.g. 0,2 = only those, none = stop) ").strip().lower()
        if not answer:
            return ReviewDecision(keep=list(range(len(objectives.skills))))
        if answer == "none":
            return ReviewDecision(keep=[])
        try:
            return ReviewDecision(keep=[int(n) for n in answer.split(",")])
        except ValueError:
            print("Please type numbers separated by commas.")


# Next to this script, git-ignored. Only for terminal runs: the Foundry host brings its own storage.
CHECKPOINT_DIR = Path(__file__).parent / ".checkpoints"


async def pick_checkpoint(storage: FileCheckpointStorage, workflow_name: str) -> str:
    """List the saved checkpoints and return the id to resume from: the one you typed, or the newest."""
    checkpoints = sorted(await storage.list_checkpoints(workflow_name=workflow_name), key=lambda c: c.timestamp)
    if not checkpoints:
        sys.exit("No checkpoints yet. Start a run first.")
    for c in checkpoints:
        waiting = "waiting for a human" if c.pending_request_info_events else ""
        print(f"  {c.checkpoint_id}  {c.timestamp[:19]}  superstep {c.iteration_count}  {waiting}")
    return sys.argv[2] if len(sys.argv) > 2 else checkpoints[-1].checkpoint_id


async def main() -> None:
    workflow = build_workflow()  # one fresh workflow per run
    # Passed to run(), not to build_workflow(): the Foundry host uses that factory too, and
    # it refuses a workflow that already has its own checkpoint storage.
    storage = FileCheckpointStorage(CHECKPOINT_DIR)
    if sys.argv[1:2] == ["--resume"]:
        checkpoint_id = await pick_checkpoint(storage, workflow.name)
        print(f"Resuming from {checkpoint_id}")
        # No subject: it is in the checkpoint. Finished steps don't run again.
        result = await workflow.run(checkpoint_id=checkpoint_id, checkpoint_storage=storage)
    else:
        subject = sys.argv[1] if len(sys.argv) > 1 else "multi-agent orchestration"
        result = await workflow.run(subject, checkpoint_storage=storage)
    # Paused? Answer every open question and continue the SAME workflow with run(responses=...).
    # A loop, because SkillReview asks again after an unknown number.
    while requests := result.get_request_info_events():
        answers = {event.request_id: ask_in_terminal(event.data) for event in requests}
        # The storage counts for one run() call only, so pass it again.
        result = await workflow.run(responses=answers, checkpoint_storage=storage)
    for output in result.get_outputs():
        print("\n" + output)
    if not result.get_outputs():
        print("Nothing left to do: this checkpoint is from a finished run.")


if __name__ == "__main__":
    asyncio.run(main())
