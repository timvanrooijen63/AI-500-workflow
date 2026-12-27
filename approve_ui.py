"""A tiny web page to start the hosted workflow and approve the skills (human-in-the-loop).

Shows:
- The app "in between": the browser talks to this script, this script talks to the agent.
  The Azure token stays here and never reaches the browser.
- One review = two Responses calls: a subject, then a function_call_output with the answer.
- Streaming: the workflow's events come in one by one (SSE). This script picks out what the page
  needs and passes it on right away, as one JSON object per line.
- Both calls carry the same trace ID, so the whole run is ONE trace in Foundry.

Run:    uv run approve_ui.py          then open http://localhost:8000
        Calls the DEPLOYED study-material-workflow (needs `az login`).
Local:  WORKFLOW_URL=http://localhost:8088/responses uv run approve_ui.py
        Calls your own `uv run hosted_workflow.py` instead.
"""

import json
import os
import secrets
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from azure.identity import DefaultAzureCredential
from dotenv import load_dotenv

from common import setting

load_dotenv()
PAGE = Path(__file__).parent / "approve.html"
CREDENTIAL = DefaultAzureCredential()  # your `az login`


def workflow_url() -> str:
    if url := os.environ.get("WORKFLOW_URL"):
        return url
    project = setting("FOUNDRY_PROJECT_ENDPOINT")
    return f"{project}/agents/study-material-workflow/endpoint/protocols/openai/responses?api-version=v1"


def new_traceparent() -> str:
    """W3C trace header: version - trace ID (16 bytes) - parent span ID (8 bytes) - 01 = record it."""
    return f"00-{secrets.token_hex(16)}-{secrets.token_hex(8)}-01"


def call_workflow(body: dict, traceparent: str) -> Iterator[dict]:
    """Send one Responses request; yield each update for the page as soon as it arrives."""
    url, headers = workflow_url(), {"traceparent": traceparent}
    if url.startswith("https://"):  # Foundry. A local workflow needs no token, so don't send one.
        headers["Authorization"] = f"Bearer {CREDENTIAL.get_token('https://ai.azure.com/.default').token}"
    question = None
    # httpx.stream, not httpx.post: post() would wait for the complete answer.
    # The timeout is the longest silence between two events; the summarizer takes a while.
    with httpx.stream("POST", url, json={**body, "stream": True}, headers=headers, timeout=300) as reply:
        if reply.is_error:
            reply.read()  # a streamed body isn't loaded until you ask for it
            raise RuntimeError(f"HTTP {reply.status_code}: {reply.text[:500]}")
        for line in reply.iter_lines():
            if not line.startswith("data: {"):  # SSE also has "event:" lines, blank lines, keep-alives
                continue
            event = json.loads(line.removeprefix("data: "))
            if event["type"] == "response.output_item.done":  # one complete item
                item = event["item"]
                if item["type"] == "structured_outputs":  # the Summarizer's intermediate output
                    yield {"summary": item["output"]}
                elif item["type"] == "message":
                    yield {"result": "\n".join(part["text"] for part in item["content"])}
                elif item["type"] == "function_call" and item["name"] == "request_info":
                    question = item  # don't show it yet: see response.completed
            elif event["type"] == "response.completed":
                if question:
                    # Paused. Only now has the host saved the run, so only now can it be answered.
                    # The page keeps these ids and sends them back with the answer.
                    response = event["response"]
                    ids = {
                        "response_id": response["id"],
                        "session_id": response.get("agent_session_id"),
                        "call_id": question["call_id"],
                        "traceparent": traceparent,
                    }
                    yield {"ids": ids, "skills": json.loads(question["arguments"])["request"]["skills"]}
                return
            elif event["type"] in ("response.failed", "response.incomplete", "error"):
                # The HTTP status was already 200, so a later failure arrives as an event.
                error = event.get("response", event).get("error") or event
                raise RuntimeError(error.get("message") or json.dumps(error)[:500])
    raise RuntimeError("The stream stopped before the workflow was done.")


def start(data: dict, traceparent: str) -> Iterator[dict]:
    return call_workflow({"input": data["subject"]}, traceparent)


def approve(data: dict, traceparent: str) -> Iterator[dict]:
    ids = data["ids"]
    answer = {
        "type": "function_call_output",
        "call_id": ids["call_id"],
        "output": json.dumps({"keep": data["keep"]}),  # = ReviewDecision; empty list = stop
    }
    body = {"previous_response_id": ids["response_id"], "input": [answer]}
    if ids["session_id"]:  # the paused run is stored under this session
        body["agent_session_id"] = ids["session_id"]
    return call_workflow(body, traceparent)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/":
            self.reply(200, "text/html; charset=utf-8", PAGE.read_bytes())
        else:
            self.reply(404, "text/plain", b"not found")

    def do_POST(self) -> None:
        action = {"/start": start, "/approve": approve}.get(self.path)
        # Requiring JSON stops other websites in your browser from posting to this script.
        if action is None or self.headers.get("Content-Type") != "application/json":
            self.reply(404, "text/plain", b"not found")
            return
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        # Objectives runs in the start request, the summarizer in the approve request. A trace
        # normally covers one request, so start picks a trace ID and approve sends it again.
        traceparent = data["ids"]["traceparent"] if action is approve else new_traceparent()
        # No Content-Length: we don't know the size yet. The browser reads until we close.
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")  # one JSON object per line
        self.end_headers()
        try:
            self.send_line({"trace_id": traceparent.split("-")[1]})  # first: you need it on errors too
            for update in action(data, traceparent):
                self.send_line(update)
        except ConnectionError:
            pass  # the browser tab was closed: nobody left to tell
        except Exception as error:  # show every problem on the page; this is a learning tool
            self.send_line({"error": f"{type(error).__name__}: {error}"})

    def send_line(self, update: dict) -> None:
        self.wfile.write(json.dumps(update).encode() + b"\n")

    def reply(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    print(f"Open http://localhost:8000  (workflow: {workflow_url()})", flush=True)
    # 127.0.0.1: only this computer can open the page. It acts with YOUR Azure login.
    ThreadingHTTPServer(("127.0.0.1", 8000), Handler).serve_forever()
