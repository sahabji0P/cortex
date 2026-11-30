from types import SimpleNamespace
from typing import cast

import pytest
from anthropic import AsyncAnthropic, Omit

from app.adapters.anthropic_adp import AnthropicAdapterClass


def test_stream_message_passes_the_request_to_the_sdk() -> None:
    adapter = AnthropicAdapterClass()
    opened: list[dict[str, object]] = []

    def stream(**kwargs: object) -> str:
        opened.append(kwargs)
        return "manager"

    adapter._client = cast(
        "AsyncAnthropic", SimpleNamespace(messages=SimpleNamespace(stream=stream))
    )
    tool = adapter.Tools.function(name="lookup", description="Look up.", parameters={})

    manager = adapter.stream_message(
        model="Fable 5.2",
        messages=[{"role": "user", "content": "hi"}],
        tools=[tool],
        tool_choice={"type": "none"},
        cache_control={"type": "ephemeral"},
    )

    assert cast("object", manager) == "manager"
    (request,) = opened
    assert request["model"] == "claude-fable-5-2"
    assert request["max_tokens"] == 64_000
    assert request["tools"] == [tool]
    assert request["tool_choice"] == {"type": "none"}
    assert request["cache_control"] == {"type": "ephemeral"}
    assert isinstance(request["thinking"], Omit)


def test_tool_builders() -> None:
    tools = AnthropicAdapterClass.Tools
    schema: dict[str, object] = {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
        "additionalProperties": False,
    }

    assert tools.function(name="lookup", description="Look up.", parameters=schema) == {
        "name": "lookup",
        "description": "Look up.",
        "input_schema": schema,
        "strict": True,
    }
    eager = tools.function(
        name="lookup", description="Look up.", parameters=schema, eager_input_streaming=True
    )
    assert eager.get("eager_input_streaming") is True


async def test_the_client_needs_an_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = AnthropicAdapterClass()
    monkeypatch.setattr("app.adapters.anthropic_adp.settings.anthropic_api_key", "")
    await adapter.initialize()
    await adapter.close()

    with pytest.raises(RuntimeError, match="API key not configured"):
        _ = adapter.client

    monkeypatch.setattr("app.adapters.anthropic_adp.settings.anthropic_api_key", "sk-ant-test")
    await adapter.initialize()
    assert adapter.client.api_key == "sk-ant-test"
    await adapter.close()


def test_stream_message_without_tools_sends_no_tool_choice_either() -> None:
    adapter = AnthropicAdapterClass()
    opened: list[dict[str, object]] = []

    def stream(**kwargs: object) -> None:
        opened.append(kwargs)

    adapter._client = cast(
        "AsyncAnthropic", SimpleNamespace(messages=SimpleNamespace(stream=stream))
    )
    adapter.stream_message(
        model="Haiku 5.5",
        messages=[{"role": "user", "content": "hi"}],
        tools=[],
        tool_choice={"type": "auto"},
    )

    (request,) = opened
    assert isinstance(request["tools"], Omit)
    assert isinstance(request["tool_choice"], Omit)
