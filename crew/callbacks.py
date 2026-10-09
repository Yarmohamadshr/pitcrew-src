"""Callbacks: code that runs around each agent, where CODE (not the prompt) enforces things. SPEC §10.4.

ADK calls these at fixed moments of an agent's life:

    before_agent  → RESUME. Ask the gate "did this agent already finish in this run?" If yes,
                    replay its saved output as the agent's answer, so it lands back in session
                    state. ADK then SKIPS the agent: no model call, no cost. The next agent still runs, because
                    ADK ends only this agent's part (verified in google-adk 2.11 base_agent.py).
    after_agent   → SAVE. Send the agent's output (state[output_key]) to POST /runs/{id}/steps.
    before_tool   → GUARD. A tool not on this agent's list is refused before it runs (defense in
                    depth: the gate would refuse the action anyway). A call that arrives cut off
                    (missing arguments) gets a clear "you hit the output limit" message.
    after_tool    → BREAKER. Three failed tool calls in a row stop the agent with a reason.

before_model (wrapping outside text in <data> tags) arrives with the injection controls on Day 7.

If the gate can't be reached, resume and save raise instead of guessing. Running an agent "blind"
could pay for work twice; failing loud stops the run with a reason.
"""

from __future__ import annotations

import inspect
import json
from typing import Any, Callable

from google.genai import types

from crew.tools import _send

MAX_FAILURES_IN_A_ROW = 3


def make_callbacks(agent: str, run_id: str, token: str, output_key: str,
                   tool_names: set[str]) -> dict[str, Callable]:
    """The callbacks for one agent, ready to pass to LlmAgent(**make_callbacks(...))."""

    async def resume(callback_context) -> types.Content | None:
        steps = await _send(token, "GET", f"/runs/{run_id}/steps")
        if isinstance(steps, dict):  # an error dict, not a list
            raise RuntimeError(f"{agent}: can't read finished steps from the gate: {steps.get('message')}")
        done = next((s for s in steps if s["step"] == agent), None)
        if done is None:
            return None                                   # not finished yet → run the agent
        # REPLAY the saved output as this agent's final answer. ADK copies an agent's final text
        # into state[output_key] (parsing it as JSON when the agent has an output_schema), so the
        # replayed text must BE the output. A note like "already finished" would overwrite it.
        # Measured 2026-10-09: with a note, the next agent read the note as the brand doc.
        value = done["output"]["value"]
        callback_context.state[output_key] = value        # the value itself (a dict stays a dict)
        return types.Content(role="model", parts=[types.Part(
            text=value if isinstance(value, str) else json.dumps(value))])

    async def save(callback_context) -> None:
        value = callback_context.state.get(output_key)
        if value is None:
            raise RuntimeError(f"{agent} finished without writing state[{output_key!r}]")
        saved = await _send(token, "POST", f"/runs/{run_id}/steps",
                            {"step": agent, "output": {"output_key": output_key, "value": value}})
        if saved.get("status") == "error":
            raise RuntimeError(f"{agent}: the gate didn't save the step: {saved.get('message')}")
        return None

    failures = {"in_a_row": 0}

    def strike(message: str) -> dict:
        """One more failed tool call. Three in a row stops the agent: retrying the same broken call
        only spends money (measured 10/9: 11 identical cut-off calls, $1.40, before this existed)."""
        failures["in_a_row"] += 1
        if failures["in_a_row"] >= MAX_FAILURES_IN_A_ROW:
            raise RuntimeError(f"{agent} stopped: {MAX_FAILURES_IN_A_ROW} failed tool calls in a row; last: {message}")
        return {"ok": False, "error": message}

    async def guard_tool(tool, args: dict[str, Any], tool_context) -> dict | None:
        if tool.name not in tool_names:
            return {"ok": False, "error": f"{agent} has no tool named {tool.name}"}
        func = getattr(tool, "func", None)
        if func is not None:
            required = [n for n, p in inspect.signature(func).parameters.items()
                        if p.default is inspect.Parameter.empty and n != "tool_context"]
            missing = [n for n in required if n not in args]
            if missing:  # the model's answer hit its output limit in the middle of this call
                return {"ok": False, "error": f"your call to {tool.name} was cut off (missing {missing}): the answer "
                              "hit the output limit. Write a much shorter file, or split it."}
        return None                                       # allowed → ADK runs the tool
    # (No counting here: ADK runs after_tool even when before_tool refused, so count_result
    # sees every failure exactly once, including these refusals.)

    async def count_result(tool, args: dict[str, Any], tool_context, tool_response) -> None:
        failed = isinstance(tool_response, dict) and (
            tool_response.get("ok") is False or tool_response.get("status") == "error")
        if failed:
            strike(str(tool_response.get("error") or tool_response.get("message"))[:200])
        else:
            failures["in_a_row"] = 0
        return None                                       # keep the tool's own answer

    return {"before_agent_callback": resume, "after_agent_callback": save,
            "before_tool_callback": guard_tool, "after_tool_callback": count_result}
