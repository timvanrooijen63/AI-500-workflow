"""A tiny web page to start the hosted workflow and approve the skills (human-in-the-loop).

Shows:
- The app "in between": the browser talks to this script, this script talks to the agent.
  The Azure token stays here and never reaches the browser.
- One review = two Responses calls: a subject, then a function_call_output with the answer.
- Both calls carry the same trace ID, so the whole run is ONE trace in Foundry.

Run:    uv run approve_ui.py          then open http://localhost:8000
        Calls the DEPLOYED study-material-workflow (needs `az login`).
Local:  WORKFLOW_URL=http://localhost:8088/responses uv run approve_ui.py
        Calls your own `uv run hosted_workflow.py` instead.
"""

import json
import os
import secrets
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


def call_workflow(body: dict, traceparent: str) -> dict:
    """Send one Responses request; return only what the page needs."""
    url, headers = workflow_url(), {"traceparent": traceparent}
    if url.startswith("https://"):  # Foundry. A local workflow needs no token, so don't send one.
        headers["Authorization"] = f"Bearer {CREDENTIAL.get_token('https://ai.azure.com/.default').token}"
    reply = httpx.post(url, json=body, headers=headers, timeout=300)  # the summarizer takes a while
    if reply.is_error:
        raise RuntimeError(f"HTTP {reply.status_code}: {reply.text[:500]}")
    response = reply.json()
    if response.get("error"):
        raise RuntimeError(response["error"]["message"])

    for item in response["output"]:
        if item["type"] == "function_call" and item["name"] == "request_info":
            # Paused. The page keeps these ids and sends them back with the answer.
            ids = {
                "response_id": response["id"],
                "session_id": response.get("agent_session_id"),
                "call_id": item["call_id"],
                "traceparent": traceparent,
            }
            return {"ids": ids, "skills": json.loads(item["arguments"])["request"]["skills"]}
    texts = [part["text"] for item in response["output"] if item["type"] == "message" for part in item["content"]]
    return {"result": "\n".join(texts)}


def start(data: dict, traceparent: str) -> dict:
    return call_workflow({"input": data["subject"]}, traceparent)


def approve(data: dict, traceparent: str) -> dict:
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
        try:
            result = action(data, traceparent)
        except Exception as error:  # show every problem on the page; this is a learning tool
            result = {"error": f"{type(error).__name__}: {error}"}
        result["trace_id"] = traceparent.split("-")[1]  # also on errors: that's when you need it
        self.reply(200, "application/json", json.dumps(result).encode())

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
