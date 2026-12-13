"""The Vercel adapter and the model over it: AI Gateway Chat Completions, its stream,
and its usage."""

from types import SimpleNamespace
from typing import Any, cast

import pytest
from openai import omit

from app.adapters.vercel_adp import VercelAdapterClass


async def test_no_key_means_no_client_and_a_key_makes_one_for_the_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = "app.adapters.vercel_adp.settings"
    monkeypatch.setattr(f"{settings}.vercel_gateway_api_key", "")
    adapter = VercelAdapterClass()
    await adapter.initialize()
    assert not adapter.configured

    monkeypatch.setattr(f"{settings}.vercel_gateway_api_key", "vck_test")
    adapter = VercelAdapterClass()
    await adapter.initialize()
    assert adapter.configured
    assert adapter.client.api_key == "vck_test"
    assert str(adapter.client.base_url) == "https://ai-gateway.vercel.sh/v1/"
    await adapter.close()


class _Completions:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def create(self, **request: Any) -> Any:
        self.calls.append(request)
        return _Stream([])


def _adapter(completions: _Completions) -> VercelAdapterClass:
    adapter = VercelAdapterClass()
    adapter._client = cast(
        "Any", SimpleNamespace(chat=SimpleNamespace(completions=completions))
    )
    return adapter


async def test_a_worker_without_tools_omits_the_empty_list_and_choice() -> None:
    completions = _Completions()
    await _adapter(completions).stream_completion(
        model="Gemini 3.6 Flash", messages=[{"role": "user", "content": "x"}],
        tools=[], tool_choice="auto",
    )
    [request] = completions.calls
    assert request["tools"] is omit and request["tool_choice"] is omit


async def test_the_app_s_model_name_is_sent_as_the_gateway_s_id_and_usage_is_asked_for() -> None:
    completions = _Completions()

    await _adapter(completions).stream_completion(
        model="Kimi K2.5", messages=[{"role": "user", "content": "x"}]
    )

    [request] = completions.calls
    assert request["model"] == "moonshotai/kimi-k2.5"
    assert request["stream"] is True
    # The last chunk then says what was used, which is what a cost is worked out from.
    assert request["stream_options"] == {"include_usage": True}


async def test_each_listed_model_is_sent_as_a_model_the_gateway_serves() -> None:
    completions = _Completions()
    adapter = _adapter(completions)

    for name in ("Gemini 3.6 Flash", "Kimi K2.5", "DeepSeek V4 Pro"):
        await adapter.stream_completion(model=name, messages=[])

    assert [request["model"] for request in completions.calls] == [
        "google/gemini-3.6-flash",
        "moonshotai/kimi-k2.5",
        "deepseek/deepseek-v4-pro",
    ]


async def test_reasoning_effort_and_a_format_are_passed_on() -> None:
    completions = _Completions()
    format = {
        "type": "json_schema",
        "json_schema": {"name": "answer", "schema": {"type": "object"}, "strict": True},
    }

    await _adapter(completions).stream_completion(
        model="DeepSeek V4 Pro",
        messages=[],
        reasoning_effort="low",
        max_tokens=500,
        response_format=format,
    )

    [request] = completions.calls
    assert request["reasoning_effort"] == "low"
    assert request["max_tokens"] == 500
    assert request["response_format"] == format


def test_a_function_tool_is_strict_only_when_asked_for() -> None:
    strict = VercelAdapterClass.Tools.function(
        name="look_up", description="Look.", parameters={"type": "object"}
    )
    loose = VercelAdapterClass.Tools.function(
        name="other", description="Do.", parameters={"type": "object"}, strict=False
    )

    assert strict == {
        "type": "function",
        "function": {
            "name": "look_up",
            "description": "Look.",
            "parameters": {"type": "object"},
            "strict": True,
        },
    }
    assert loose["function"] == {
        "name": "other",
        "description": "Do.",
        "parameters": {"type": "object"},
    }


class _Stream:
    def __init__(self, chunks: list[Any]) -> None:
        self._chunks = chunks
        self.closed = False

    async def __aenter__(self) -> "_Stream":
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True

    async def __aiter__(self) -> Any:
        for chunk in self._chunks:
            yield chunk
