"""Tests for the Claude tool-use loop, without network access.

The first group drives ClaudeAgent with a scripted fake client; the last test goes
through the real Anthropic SDK with a mocked HTTP transport to check the request shape.
"""
import json

import httpx2
import pytest
from anthropic import Anthropic
from anthropic.types.beta import BetaMessage

from app.agent.claude_agent import FALLBACK_BETA, ClaudeAgent
from app.agent.tools import TOOLS
from app.config import Settings


def msg(content, stop_reason="tool_use", mid="msg_1"):
    return BetaMessage.model_validate({
        "id": mid, "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": content,
        "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 10},
    })


def tool_use(tid, name, inp):
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


class FakeMessages:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def create(self, **params):
        self.calls.append(json.loads(json.dumps(params, default=str)))
        step = self.script.pop(0)
        return step(params) if callable(step) else step


class FakeClient:
    def __init__(self, script):
        self.beta = type("Beta", (), {})()
        self.beta.messages = FakeMessages(script)


@pytest.fixture()
def settings(db_path):
    return Settings(db_path=db_path, agent_mode="claude", anthropic_api_key="test-key")


def present_from_last_result(params):
    # Find the result_id the agent returned for the corrected query.
    last = params["messages"][-1]["content"][0]["content"]
    rid = json.loads(last)["result_id"]
    return msg([tool_use("t3", "present_results", {
        "result_id": rid, "chart_type": "bar", "x": "region", "y": ["revenue"], "group": None,
        "title": "Revenue by region", "follow_up_questions": ["How did that change vs last month?"]})])


def test_loop_retries_failed_sql_and_presents(settings, warehouse, conv):
    script = [
        msg([{"type": "text", "text": "Let me check."},
             tool_use("t1", "run_sql", {"sql": "SELECT region, SUM(revenu) FROM monthly_kpis", "purpose": "Try"})]),
        msg([tool_use("t2", "run_sql", {"sql": "SELECT region, ROUND(SUM(revenue), 2) AS revenue FROM monthly_kpis "
                                               "WHERE month = '2026-10' GROUP BY region ORDER BY revenue DESC",
                                        "purpose": "Revenue by region, Oct 2026"})]),
        present_from_last_result,
        msg([{"type": "text", "text": "**North America** led revenue in Oct 2026."}], stop_reason="end_turn"),
    ]
    client = FakeClient(script)
    agent = ClaudeAgent(warehouse, settings, client=client)
    events = list(agent.run("Revenue by region last month", conv))

    results = [e for e in events if e["type"] == "tool_result"]
    assert [r["ok"] for r in results] == [False, True, True]
    assert "no such column" in results[0]["error"]

    calls = client.beta.messages.calls
    # The SQL error went back to the model as an is_error tool_result.
    err_block = calls[1]["messages"][-1]["content"][0]
    assert err_block["is_error"] is True and "SQL error" in err_block["content"]
    # Request shape
    assert calls[0]["model"] == "claude-opus-5-5"
    assert calls[0]["thinking"] == {"type": "adaptive"}
    assert calls[0]["betas"] == [FALLBACK_BETA] and calls[0]["fallbacks"] == "default"
    assert "monthly_kpis" in calls[0]["system"]

    final = [e for e in events if e["type"] == "final"][0]["turn"]
    assert final["answer"].startswith("**North America**")
    assert final["chart"]["type"] == "bar" and final["follow_ups"]
    assert final["result"]["columns"] == ["region", "revenue"]
    # History saved: user, assistant, tool results..., final assistant
    roles = [m["role"] for m in conv.llm_messages]
    assert roles[0] == "user" and roles[-1] == "assistant" and len(roles) == 8


def test_second_turn_includes_history(settings, warehouse, conv):
    client = FakeClient([
        msg([{"type": "text", "text": "First answer"}], stop_reason="end_turn"),
        msg([{"type": "text", "text": "Second answer"}], stop_reason="end_turn"),
    ])
    agent = ClaudeAgent(warehouse, settings, client=client)
    list(agent.run("first?", conv))
    list(agent.run("second?", conv))
    second = client.beta.messages.calls[1]["messages"]
    assert [m["role"] for m in second] == ["user", "assistant", "user"]
    assert second[-1]["content"] == "second?"


def test_step_limit_forces_final_answer(settings, warehouse, conv):
    settings = Settings(db_path=settings.db_path, agent_mode="claude", anthropic_api_key="k", max_agent_steps=2)
    client = FakeClient([
        msg([tool_use("t1", "list_tables", {})]),
        msg([{"type": "text", "text": "Done with what I have."}], stop_reason="end_turn"),
    ])
    agent = ClaudeAgent(warehouse, settings, client=client)
    events = list(agent.run("q", conv))
    assert client.beta.messages.calls[-1]["tool_choice"] == {"type": "none"}
    assert [e for e in events if e["type"] == "answer"][0]["text"] == "Done with what I have."


def test_refusal_is_handled(settings, warehouse, conv):
    client = FakeClient([msg([], stop_reason="refusal")])
    events = list(ClaudeAgent(warehouse, settings, client=client).run("q", conv))
    assert "can't help" in [e for e in events if e["type"] == "answer"][0]["text"]


def test_fallbacks_can_be_disabled(db_path, warehouse, conv):
    settings = Settings(db_path=db_path, agent_mode="claude", anthropic_api_key="k", claude_fallbacks="off")
    client = FakeClient([msg([{"type": "text", "text": "ok"}], stop_reason="end_turn")])
    list(ClaudeAgent(warehouse, settings, client=client).run("q", conv))
    assert "fallbacks" not in client.beta.messages.calls[0]


def test_tool_schemas_are_strict():
    for tool in TOOLS:
        assert tool["strict"] is True
        assert tool["input_schema"]["additionalProperties"] is False
        assert set(tool["input_schema"]["required"]) == set(tool["input_schema"]["properties"])


def test_real_sdk_request_and_round_trip(settings, warehouse, conv):
    """Drive the real SDK over a mocked transport: validates params serialize and blocks round-trip."""
    bodies = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        bodies.append((dict(request.headers), body))
        if len(bodies) == 1:
            content = [{"type": "thinking", "thinking": "", "signature": "sig"},
                       tool_use("toolu_1", "run_sql", {"sql": "SELECT COUNT(*) AS n FROM regions", "purpose": "Count"})]
            stop = "tool_use"
        else:
            content = [{"type": "text", "text": "There are 5 regions."}]
            stop = "end_turn"
        return httpx2.Response(200, json={
            "id": f"msg_{len(bodies)}", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 5, "output_tokens": 5}})

    client = Anthropic(api_key="test", base_url="https://api.example.test",
                       http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    events = list(ClaudeAgent(warehouse, settings, client=client).run("How many regions?", conv))
    headers, first = bodies[0]
    assert FALLBACK_BETA in headers.get("anthropic-beta", "")
    assert first["output_config"] == {"effort": "medium"} and first["tool_choice"] == {"type": "auto"}
    assert {t["name"] for t in first["tools"]} == {"list_tables", "describe_table", "run_sql", "present_results"}
    second = bodies[1][1]["messages"]
    # The thinking block is passed back unchanged, and the tool result follows it.
    assert second[1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig"}
    assert second[2]["content"][0]["tool_use_id"] == "toolu_1"
    final = [e for e in events if e["type"] == "final"][0]["turn"]
    assert final["answer"] == "There are 5 regions." and final["result"]["rows"] == [[5]]
