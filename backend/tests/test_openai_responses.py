"""
OpenAI models that take tools only through the Responses API.

Autopilot failed every step on gpt-6.2-sol with 400 "Function tools with
reasoning_effort are not supported for gpt-6.2-sol in /v1/chat/completions. To use
function tools, use /v1/responses or set reasoning_effort to 'none'". The tool loop
now moves such a model to the Responses API. No network: the client is a fake.

    cd backend && python -m unittest tests.test_openai_responses
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent  # noqa: E402

REFUSAL = ("Error code: 400 - {'error': {'message': \"Function tools with reasoning_effort are not "
           "supported for gpt-6.2-sol in /v1/chat/completions. To use function tools, use "
           "/v1/responses or set reasoning_effort to 'none'.\"}}")
TOOLS = [{"name": "positions", "description": "Open positions", "input_schema": {"type": "object", "properties": {}}}]


def call_item():
    return NS(type="function_call", call_id="call_1", name="positions", arguments='{"account": "1"}')


class FakeResponses:
    """Turn 1 asks for a tool; turn 2 answers in text."""
    def __init__(self):
        self.calls = []

    def create(self, **kw):
        self.calls.append({**kw, "input": list(kw["input"])})
        usage = NS(input_tokens=100, output_tokens=20, input_tokens_details=NS(cached_tokens=40))
        if len(self.calls) == 1:
            reasoning = NS(type="reasoning", id="rs_1")
            return iter([NS(type="response.output_item.done", item=call_item()),
                         NS(type="response.completed", response=NS(usage=usage, output=[reasoning, call_item()]))])
        msg = NS(type="message", role="assistant")
        return iter([NS(type="response.output_text.delta", delta="No positions"),
                     NS(type="response.output_text.delta", delta=" are open."),
                     NS(type="response.completed", response=NS(usage=usage, output=[msg]))])


class FakeChat:
    def __init__(self, fail=True):
        self.fail, self.n = fail, 0

    def create(self, **kw):
        self.n += 1
        raise RuntimeError(REFUSAL if self.fail else "some other 400")


class FakeClient:
    def __init__(self, fail=True):
        self.responses = FakeResponses()
        self.chat = NS(completions=FakeChat(fail))


def run(client, model="gpt-6.2-sol", provider="openai"):
    with mock.patch("openai.OpenAI", return_value=client), \
         mock.patch.object(agent, "list_agent_tools", return_value=([], {})), \
         mock.patch.object(agent, "_run_batch", return_value={"call_1": {"positions": []}}), \
         mock.patch("analysis_agent._accum_usage") as acc:
        out = list(agent.run_openai("k", model, [{"role": "user", "content": "what is open?"}], [],
                                    provider=provider, tools=TOOLS, system="You trade."))
    return out, acc


class MovesToResponses(unittest.TestCase):
    def setUp(self):
        agent._RESPONSES_ONLY.clear()

    def test_refused_tools_run_on_responses(self):
        client = FakeClient()
        out, acc = run(client)
        kinds = [e["type"] for e in out]
        self.assertEqual(kinds, ["tool_call", "tool_result", "text", "text", "done"])
        self.assertEqual("".join(e["text"] for e in out if e["type"] == "text"), "No positions are open.")
        first, second = client.responses.calls
        self.assertEqual(first["instructions"], "You trade.")
        self.assertEqual(first["tools"][0], {"type": "function", "name": "positions", "description": "Open positions",
                                             "parameters": {"type": "object", "properties": {}}, "strict": False})
        self.assertEqual(first["input"], [{"role": "user", "content": "what is open?"}])
        # The reasoning item and the call go back, then the tool's answer.
        self.assertEqual([getattr(i, "type", None) or i.get("type") or i.get("role") for i in second["input"]],
                         ["user", "reasoning", "function_call", "function_call_output"])
        self.assertEqual(second["input"][-1]["call_id"], "call_1")
        self.assertEqual(acc.call_args_list[0].args[2:], (100, 20, 40))

    def test_the_model_is_remembered(self):
        run(FakeClient())
        client = FakeClient()
        run(client)
        self.assertEqual(client.chat.completions.n, 0)       # straight to Responses
        self.assertIn("gpt-6.2-sol", agent._RESPONSES_ONLY)

    def test_other_errors_and_providers_are_not_moved(self):
        with self.assertRaises(RuntimeError):
            run(FakeClient(fail=False))
        with self.assertRaises(RuntimeError):
            run(FakeClient(), provider="openrouter")          # Responses is OpenAI's own
        self.assertEqual(agent._RESPONSES_ONLY, set())

    def test_history_with_tool_calls_converts(self):
        ins, items = agent._responses_input([
            {"role": "system", "content": "S"},
            {"role": "user", "content": [{"type": "text", "text": "hi"},
                                         {"type": "image_url", "image_url": {"url": "data:x"}}]},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "positions", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "[]"},
        ])
        self.assertEqual(ins, "S")
        self.assertEqual(items, [
            {"role": "user", "content": [{"type": "input_text", "text": "hi"},
                                         {"type": "input_image", "image_url": "data:x"}]},
            {"type": "function_call", "call_id": "c1", "name": "positions", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "c1", "output": "[]"},
        ])


if __name__ == "__main__":
    unittest.main()
