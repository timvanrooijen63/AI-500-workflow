# AI-500 study material workflow

A training project for Microsoft exam
[AI-500: Designing and Implementing Multi-Agent AI Solutions](https://learn.microsoft.com/en-us/credentials/certifications/exams/ai-500/).
It is a small **multi-agent workflow** built with **Microsoft Agent Framework** (Python) and
served as a **Foundry hosted agent**. The goal is learning, not finished software.

## What it does

You give it a study subject (e.g. `human-in-the-loop`). The workflow then:

1. **Objectives**: reads the exam skills from `exame.md` and asks the separately deployed
   `objectives-agent` (Claude Haiku) to pick the relevant ones. Code validates the result.
2. **Skill review**: pauses until you say which skills to keep (human-in-the-loop, every run).
3. **Summarizer**: asks `summarizer-agent` (Claude Haiku) for a structured summary.
4. **Fan-out**: *Study page* *(still a dummy)* and *Quiz writer* (`quiz-writer-agent`) run in parallel.
5. **Loop**: `quiz-checker-agent` takes the quiz without the answer key. Code compares the answers, and
   sends a bad quiz back to the writer, 3 attempts at most.
6. **Fan-in**: *Publisher* waits for both and combines the results as text.

```
Objectives ─► Skill review ─► Summarizer ─┬─► Study page ───────────────────────────────────┬─► Publisher
                 (human)                  └─► Quiz writer ◄─► Quiz checker ─► Quiz renderer ┘
```

`azure.yaml` defines six hosted agents:

| Hosted agent | Code | Notes |
| --- | --- | --- |
| `objectives-agent` | `agents/objectives/` | Has its own copy of the Claude key |
| `summarizer-agent` | `agents/summarizer/` | Has its own copy of the Claude key |
| `study-page-agent` | `agents/study_page/` | Has its own copy of the Claude key; the workflow doesn't call it yet |
| `quiz-writer-agent` | `agents/quiz_writer/` | Has its own copy of the Claude key |
| `quiz-checker-agent` | `agents/quiz_checker/` | Has its own copy of the Claude key |
| `study-material-workflow` | this folder (`hosted_workflow.py`) | Calls the objectives, summarizer and quiz agents over the network; no LLM code of its own |

## Requirements

- Python 3.13 and [uv](https://docs.astral.sh/uv/)
- An existing Azure AI Foundry project, and `az login`
- An Anthropic API key (for the agents in `agents/`)
- Azure Developer CLI (`azd`) or the Foundry Toolkit in VS Code, to deploy

## Setup

```bash
uv sync
cp .env.example .env   # then fill in the values
az login
```

## Run locally

```bash
# The workflow once, from the command line (subject is optional)
# To use a local summarizer instead of the deployed one, start it in a second terminal: uv run agents/summarizer/summarizer_agent.py
SUMMARIZER_A2A_URL=http://localhost:8088/a2a uv run study_material_workflow.py "human-in-the-loop"

# The same for the quiz agents (PORT, because 8088 can only be used once)
PORT=8091 uv run agents/quiz_writer/quiz_writer_agent.py     # second terminal
PORT=8092 uv run agents/quiz_checker/quiz_checker_agent.py   # third terminal
QUIZ_WRITER_A2A_URL=http://localhost:8091/a2a QUIZ_CHECKER_A2A_URL=http://localhost:8092/a2a \
  uv run study_material_workflow.py "human-in-the-loop"

# Stopped or crashed? Continue from the newest checkpoint (add an id for an earlier one)
SUMMARIZER_A2A_URL=http://localhost:8088/a2a uv run study_material_workflow.py --resume

# The workflow as a hosted agent on http://localhost:8088
uv run hosted_workflow.py
curl -s localhost:8088/responses -H 'Content-Type: application/json' \
     -d '{"input": "human-in-the-loop"}'
# It pauses for the skill review; how to answer: see the top of hosted_workflow.py

# Web page to start the workflow and approve the skills: http://localhost:8000
uv run approve_ui.py                                                      # calls the deployed workflow
WORKFLOW_URL=http://localhost:8088/responses uv run approve_ui.py         # calls your local hosted_workflow.py

# The objectives agent on its own
uv run agents/objectives/objectives_agent.py
```

The workflow calls the **deployed** agents unless you override their URL, so deploy those first (or run its steps
against your own Foundry project).

## Deploy

From VS Code (Foundry Toolkit) or with `azd deploy`. `CLAUDE_API_KEY` and
`FOUNDRY_PROJECT_ENDPOINT` are passed from your environment through `azure.yaml`.
After changing dependencies, regenerate what Foundry installs:

```bash
uv export --no-hashes --no-dev --no-emit-project -o requirements.txt
cp requirements.txt agents/objectives/requirements.txt
cp requirements.txt agents/summarizer/requirements.txt
cp requirements.txt agents/study_page/requirements.txt
cp requirements.txt agents/quiz_writer/requirements.txt
cp requirements.txt agents/quiz_checker/requirements.txt
```

## Study notes

Concept explainers live in [`docs/`](docs/index.html) (open `docs/index.html` in a browser).
The design and open questions are in [`docs/design.html`](docs/design.html).
`AGENTS.md` has the working rules for AI coding assistants and the progress checklist.

## Project layout

| Path | What it is |
| --- | --- |
| `study_material_workflow.py` | The whole workflow: executors, message types, edges |
| `hosted_workflow.py` | Serves the workflow as a Foundry hosted agent |
| `approve_ui.py`, `approve.html` | Local web page to start the workflow and approve the skills |
| `agents/objectives/` | Self-contained objectives agent, deployed on its own |
| `agents/summarizer/` | Self-contained summarizer agent; deployed on its own |
| `agents/study_page/` | Self-contained study page agent; not connected to the workflow yet |
| `agents/quiz_writer/` | Self-contained quiz writer agent (the maker), deployed on its own |
| `agents/quiz_checker/` | Self-contained quiz checker agent (the checker), deployed on its own |
| `common.py` | `setting()` helper for reading environment variables |
| `exame.md` | AI-500 study guide; input for the workflow |
| `azure.yaml` | azd config for all six hosted agents |
| `docs/` | Study explainers (HTML) |
