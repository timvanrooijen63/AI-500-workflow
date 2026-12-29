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
4. **Fan-out**: *Study page* and *Quiz writer* run in parallel *(dummies)*.
5. **Fan-in**: *Publisher* waits for both and combines the results *(dummy)*.

```
Objectives ─► Skill review ─► Summarizer ─┬─► Study page ─┬─► Publisher
                 (human)                  └─► Quiz writer ┘
```

`azure.yaml` defines four hosted agents:

| Hosted agent | Code | Notes |
| --- | --- | --- |
| `objectives-agent` | `agents/objectives/` | Has its own copy of the Claude key |
| `summarizer-agent` | `agents/summarizer/` | Has its own copy of the Claude key |
| `study-page-agent` | `agents/study_page/` | Has its own copy of the Claude key; the workflow doesn't call it yet |
| `study-material-workflow` | this folder (`hosted_workflow.py`) | Calls `objectives-agent` and `summarizer-agent` over the network; no LLM code of its own |

## Requirements

- Python 3.13 and [uv](https://docs.astral.sh/uv/)
- An existing Azure AI Foundry project, and `az login`
- An Anthropic API key (for `objectives-agent`, `summarizer-agent` and `study-page-agent`)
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
| `common.py` | `setting()` helper for reading environment variables |
| `exame.md` | AI-500 study guide; input for the workflow |
| `azure.yaml` | azd config for all four hosted agents |
| `docs/` | Study explainers (HTML) |
