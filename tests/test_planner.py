from types import SimpleNamespace

import anthropic
import httpx
import pytest

from phone_agent.actions import TOOLS, Policy
from phone_agent.planner import ClaudePlanner, PlannerError, PlannerFatal, build_prompt
from phone_agent.sim import NOTES, SimDevice


class FakeClient:
    """Looks like the Claude client. Records the request and returns a canned answer."""

    def __init__(self, response=None, error=None):
        self.request = None
        self._response, self._error = response, error
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.request = kwargs
        if self._error:
            raise self._error
        return self._response


def answer(stop_reason="tool_use", blocks=None):
    blocks = (
        blocks
        if blocks is not None
        else [
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="tool_use", name="tap", input={"element_id": 1, "reason": "open Notes"}),
        ]
    )
    return SimpleNamespace(
        stop_reason=stop_reason, content=blocks, usage=SimpleNamespace(input_tokens=321, output_tokens=45)
    )


def ask(client, screenshot=None):
    planner = ClaudePlanner(client=client, model="claude-opus-5-6", effort="low")
    screen = SimDevice().screen()
    return planner.next_action(
        "open Notes", screen, ["1. press_key -> ok"], Policy(allowed_packages=(NOTES,)), screenshot
    )


def test_returns_the_tool_call_as_an_action():
    decision = ask(FakeClient(answer()))
    assert decision.action.name == "tap" and decision.action.args["element_id"] == 1
    assert (decision.input_tokens, decision.output_tokens) == (321, 45)


def test_request_shape():
    client = FakeClient(answer())
    ask(client)
    request = client.request
    assert request["model"] == "claude-opus-5-6"
    assert request["tools"] is TOOLS
    # This model rejects a forced tool call, so the request must use auto.
    assert request["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    assert request["output_config"] == {"effort": "low"}
    assert "thinking" not in request and "temperature" not in request
    assert request["fallbacks"] == "default" and request["betas"] == ["server-side-fallback-2026-07-01"]
    text = request["messages"][0]["content"][0]["text"]
    assert "Task: open Notes" in text and "Allowed apps: com.sim.notes" in text
    assert "1. press_key -> ok" in text and '[1] TextView "Notes" (clickable)' in text


def test_every_tool_is_strict_and_closed():
    assert [tool["name"] for tool in TOOLS] == ["tap", "type_text", "scroll", "press_key", "open_app", "done"]
    for tool in TOOLS:
        schema = tool["input_schema"]
        assert tool["strict"] is True and schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"])


def test_screenshot_goes_in_as_an_image_before_the_text():
    client = FakeClient(answer())
    ask(client, screenshot=b"\x89PNG fake")
    image, text = client.request["messages"][0]["content"]
    assert image["type"] == "image" and image["source"]["media_type"] == "image/png"
    assert image["source"]["data"] == "iVBORyBmYWtl"
    assert text["type"] == "text"


@pytest.mark.parametrize("stop_reason", ["end_turn", "max_tokens", "refusal", "schema_enforcement_failed"])
def test_no_step_is_run_unless_the_model_stopped_for_a_tool_call(stop_reason):
    with pytest.raises(PlannerError, match=stop_reason):
        ask(FakeClient(answer(stop_reason=stop_reason)))


def test_history_is_cut_to_the_last_lines():
    history = [f"{n}. step" for n in range(1, 31)]
    prompt = build_prompt("t", SimDevice().screen(), history, Policy())
    assert "18. step" not in prompt and "19. step" in prompt and "30. step" in prompt
    assert "Allowed apps: any app needed for the task" in prompt


def _status_error(cls, status):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("boom", response=httpx.Response(status, request=request), body=None)


def test_bad_key_is_fatal_and_rate_limit_can_be_retried():
    with pytest.raises(PlannerFatal, match="API key"):
        ask(FakeClient(error=_status_error(anthropic.AuthenticationError, 401)))
    with pytest.raises(PlannerError, match="rate limited"):
        ask(FakeClient(error=_status_error(anthropic.RateLimitError, 429)))
    with pytest.raises(PlannerError, match="API error 503"):
        ask(FakeClient(error=_status_error(anthropic.InternalServerError, 503)))
