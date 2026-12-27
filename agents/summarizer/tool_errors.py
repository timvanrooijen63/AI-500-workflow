"""Error handling for tools, as function middleware: a wrapper around EVERY tool call.

Shows: retry, result validation and fallback (docs/16-error-handling.html).
Not run on its own: summarizer_agent.py uses it. Try it:  uv run agents/summarizer/summarizer_agent.py

Knows nothing about Learn or summaries, so another agent can use a copy of this file.
The agent decides the policy: which tools, which checks, which message.

Order in Agent(middleware=[...]), first = outermost:
    ToolFallback -> RetryTools -> ValidateResults -> the tool
Another order gives no error, but silently switches the retry off.
"""

import asyncio
import random
from collections.abc import Awaitable, Callable

from agent_framework import FunctionInvocationContext, FunctionMiddleware
from agent_framework.exceptions import ToolExecutionException


class ToolFallback(FunctionMiddleware):
    """Tell the model what to do when a tool stays down."""

    def __init__(self, messages: dict[str, str]):  # tool name -> message
        self.messages = messages

    async def process(self, context: FunctionInvocationContext, call_next: Callable[[], Awaitable[None]]) -> None:
        try:
            await call_next()
        except ToolExecutionException:
            if context.function.name not in self.messages:
                raise
            # Log it: with a fallback the run looks successful, so this line is the only warning.
            print(f"{context.function.name}: using the fallback", flush=True)
            context.result = self.messages[context.function.name]


class RetryTools(FunctionMiddleware):
    """Repeat a failed tool call, but only for tools that are safe to repeat."""

    def __init__(self, safe_tools: set[str], attempts: int = 3, base_delay: float = 1.0):
        self.safe_tools, self.attempts, self.base_delay = safe_tools, attempts, base_delay

    async def process(self, context: FunctionInvocationContext, call_next: Callable[[], Awaitable[None]]) -> None:
        # Searching twice is harmless, sending an email twice is not. So: no retry by default.
        attempts = self.attempts if context.function.name in self.safe_tools else 1
        for attempt in range(1, attempts + 1):
            try:
                await call_next()  # runs the tool; it fills context.result
                return
            except ToolExecutionException:
                # The framework hides the status code, so we can't skip permanent errors.
                print(f"{context.function.name}: attempt {attempt}/{attempts} failed", flush=True)
                if attempt == attempts:
                    raise  # give up: ToolFallback takes over
            # Backoff (1 s, 2 s) + jitter, so many agents don't all retry at the same moment.
            jitter = random.uniform(0, self.base_delay / 2)
            await asyncio.sleep(self.base_delay * 2 ** (attempt - 1) + jitter)


class ValidateResults(FunctionMiddleware):
    """Check a tool result BEFORE the model sees it. A bad result counts as a failed call.

    A check gets the result as text. It returns None (fine) or a string (give the model this
    instead), or raises ValueError (bad result).
    """

    def __init__(self, checks: dict[str, Callable[[str], str | None]]):  # tool name -> check
        self.checks = checks

    async def process(self, context: FunctionInvocationContext, call_next: Callable[[], Awaitable[None]]) -> None:
        await call_next()
        check = self.checks.get(context.function.name)
        if check is None:
            return
        result = context.result  # text, or a list of content items (MCP)
        text = result if isinstance(result, str) else "".join(c.text or "" for c in result)
        try:
            replacement = check(text)
        except ValueError as error:  # Pydantic's ValidationError is a ValueError
            print(f"{context.function.name}: invalid result", flush=True)
            raise ToolExecutionException("Invalid tool result") from error  # RetryTools sees this
        if replacement is not None:
            context.result = replacement
