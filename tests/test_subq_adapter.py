"""The SubQ adapter and the model over it: Chat Completions, its stream, and its usage."""

from types import SimpleNamespace
from typing import Any, cast

import pytest
from openai import omit

from app.adapters.subq_adp import SubQAdapterClass
from app.entities.model import (
    CallStarted,
    Item,
    ModelCall,
    Reasoning,
    RoundDone,
    Structured,
    TextDelta,
    ToolSpec,
    Usage,
    chat_usage,
    model_for,
    to_chat_messages,
)

_LOOK_UP = ToolSpec(
    name="look_up",
    description="Look something up.",
    parameters={
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
        "additionalProperties": False,
    },
)


# ---- the adapter


async def test_no_key_means_no_client_and_a_key_makes_one_for_subq(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = "app.adapters.subq_adp.settings"
    monkeypatch.setattr(f"{settings}.subq_api_key", "")
    adapter = SubQAdapterClass()
    await adapter.initialize()
    assert not adapter.configured

    monkeypatch.setattr(f"{settings}.subq_api_key", "sk-subq")
    adapter = SubQAdapterClass()
    await adapter.initialize()
    assert adapter.configured
    assert adapter.client.api_key == "sk-subq"
    assert str(adapter.client.base_url) == "https://api.subq.ai/v1/"
    await adapter.close()


class _Completions:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def create(self, **request: Any) -> Any:
        self.calls.append(request)
        return _Stream([])


async def test_a_worker_without_tools_omits_the_empty_list_and_choice() -> None:
    completions = _Completions()
    adapter = SubQAdapterClass()
    adapter._client = cast(
        "Any", SimpleNamespace(chat=SimpleNamespace(completions=completions))
    )
    await adapter.stream_completion(
        model="Savant 1.4", messages=[{"role": "user", "content": "x"}],
        tools=[], tool_choice="auto",
    )
    [request] = completions.calls
    assert request["tools"] is omit and request["tool_choice"] is omit


async def test_the_app_s_model_name_is_sent_as_subq_s_and_usage_is_asked_for() -> None:
    completions = _Completions()
    adapter = SubQAdapterClass()
    adapter._client = cast(
        "Any", SimpleNamespace(chat=SimpleNamespace(completions=completions))
    )

    await adapter.stream_completion(
        model="Savant 1.4", messages=[{"role": "user", "content": "x"}]
    )

    [request] = completions.calls
    assert request["model"] == "subq-savant-1.4"
    assert request["stream"] is True
    # The last chunk then says what was used, which is what a cost is worked out from.
    assert request["stream_options"] == {"include_usage": True}


def test_a_function_tool_is_strict_only_when_asked_for() -> None:
    strict = SubQAdapterClass.Tools.function(
        name="look_up", description="Look.", parameters={"type": "object"}
    )
    loose = SubQAdapterClass.Tools.function(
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


# ---- the history


def test_a_note_of_ours_is_a_system_message_wherever_it_falls() -> None:
    items: list[Item] = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
        {"role": "developer", "content": "it is 9:00"},
        {"role": "user", "content": "and now?"},
    ]

    assert to_chat_messages(items, "Savant 1.4") == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
        {"role": "system", "content": "it is 9:00"},
        {"role": "user", "content": "and now?"},
    ]


def test_reasoning_is_never_sent_back() -> None:
    items: list[Item] = [
        {"role": "user", "content": "hello"},
        {
            "type": "reasoning",
            "model": "Savant 1.4",
            "text": "I should greet them.",
            "block": {"type": "reasoning", "id": "rs_1", "summary": []},
        },
        {"role": "assistant", "content": "hi"},
    ]

    # Whatever model produced it: this API has no field for it.
    assert to_chat_messages(items, "Savant 1.4") == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
    ]


def test_calls_that_come_together_are_one_assistant_message_and_results_follow() -> None:
    items: list[Item] = [
        {"role": "user", "content": "look both up"},
        {"type": "function_call", "call_id": "call_1", "name": "look_up", "arguments": "{}"},
        {"type": "function_call", "call_id": "call_2", "name": "look_up", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_2", "output": "second"},
        {"type": "function_call_output", "call_id": "call_1", "output": ""},
    ]

    assert to_chat_messages(items, "Savant 1.4") == [
        {"role": "user", "content": "look both up"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "look_up", "arguments": "{}"},
                },
                {
                    "id": "call_2",
                    "type": "function",
                    "function": {"name": "look_up", "arguments": "{}"},
                },
            ],
        },
        {"role": "tool", "tool_call_id": "call_2", "content": "second"},
        # The API wants a result with content.
        {"role": "tool", "tool_call_id": "call_1", "content": "No output."},
    ]


# ---- the model over it


def _chunk(
    *,
    content: str | None = None,
    reasoning: str | None = None,
    tool_calls: list[Any] | None = None,
    finish: str | None = None,
) -> Any:
    delta = SimpleNamespace(content=content, reasoning=reasoning, tool_calls=tool_calls)
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=delta, finish_reason=finish)], usage=None
    )


def _usage_chunk(usage: Any) -> Any:
    """The last chunk of a stream asked for usage: no choices, only the counts."""
    return SimpleNamespace(choices=[], usage=usage)


def _piece(
    index: int, *, call_id: str | None = None, name: str | None = None, arguments: str = ""
) -> Any:
    return SimpleNamespace(
        index=index,
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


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


class _SubQ:
    """The adapter: each call plays the next scripted stream, and is written down."""

    def __init__(self, *streams: list[Any]) -> None:
        self._streams = list(streams)
        self.requests: list[dict[str, Any]] = []
        self.streams: list[_Stream] = []

    async def stream_completion(self, **request: Any) -> _Stream:
        self.requests.append(request)
        self.streams.append(_Stream(self._streams.pop(0)))
        return self.streams[-1]


def _model(llm: _SubQ, *tools: ToolSpec, cache_key: str | None = "gem_1") -> Any:
    return model_for(cast("SubQAdapterClass", llm), "Savant 1.4", tools, cache_key=cache_key)


async def _round(model: Any, items: list[Item], **round: Any) -> list[Any]:
    round.setdefault("think", False)
    return [
        event async for event in model.round(items, instructions="Be brief.", **round)
    ]


async def test_a_reply_streams_its_text_and_keeps_reasoning_off_the_text() -> None:
    llm = _SubQ(
        [
            _chunk(reasoning="thinking first"),
            _chunk(content="Hi "),
            _chunk(content="there.", finish="stop"),
        ]
    )

    events = await _round(_model(llm, _LOOK_UP), [{"role": "user", "content": "hello"}])

    # Reasoning is not part of the reply, but it is not thrown away either: it ends on
    # the round, with no block to send back.
    assert events == [
        TextDelta("Hi "),
        TextDelta("there."),
        RoundDone(
            [],
            reasoning=[
                Reasoning(
                    type="reasoning", model="Savant 1.4", text="thinking first", block={}
                )
            ],
        ),
    ]
    [request] = llm.requests
    # The model layer names the model as the app does; the adapter maps it to SubQ's id.
    assert request["model"] == "Savant 1.4"
    assert request["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "hello"},
    ]
    assert request["reasoning_effort"] == "low"
    assert request["prompt_cache_key"] == "gem_1"
    # A reply has no ceiling of its own: the docs recommend leaving max_tokens out.
    assert "max_tokens" not in request
    assert request["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "look_up",
                "description": "Look something up.",
                "parameters": _LOOK_UP.parameters,
                "strict": True,
            },
        }
    ]


async def test_thinking_is_asked_for_at_a_higher_effort() -> None:
    llm = _SubQ([_chunk(content="ok", finish="stop")])

    await _round(_model(llm), [{"role": "user", "content": "x"}], think=True)

    assert llm.requests[0]["reasoning_effort"] == "high"


@pytest.mark.parametrize(("level", "effort"), [("low", "low"), ("medium", "high"), ("max", "max")])
async def test_a_gems_level_is_asked_of_the_subq_model(level: str, effort: str) -> None:
    llm = _SubQ([_chunk(content="ok", finish="stop")])

    await _round(_model(llm), [{"role": "user", "content": "x"}], level=level)

    assert llm.requests[0]["reasoning_effort"] == effort


async def test_a_tool_call_is_built_from_its_pieces_and_started_once() -> None:
    llm = _SubQ(
        [
            _chunk(tool_calls=[_piece(0, call_id="call_1", name="look_up", arguments='{"q')]),
            _chunk(tool_calls=[_piece(0, arguments='uery": "x"}')]),
            _chunk(finish="tool_calls"),
        ]
    )

    events = await _round(_model(llm, _LOOK_UP), [{"role": "user", "content": "x"}])

    assert events == [
        CallStarted("look_up"),
        RoundDone([ModelCall("call_1", "look_up", '{"query": "x"}')]),
    ]


async def test_usage_counts_the_cache_apart_and_the_reasoning_inside_the_output() -> None:
    usage = SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=20,
        prompt_tokens_details=SimpleNamespace(cached_tokens=40),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=5),
    )
    llm = _SubQ([_chunk(content="ok", finish="stop"), _usage_chunk(usage)])

    events = await _round(_model(llm), [{"role": "user", "content": "x"}])

    counted = Usage(input=60, cache_read=40, cache_write=0, output=20, thinking=5)
    assert events[-1] == RoundDone([], counted)
    assert chat_usage(usage) == counted


def test_a_usage_with_no_details_is_all_input() -> None:
    usage = SimpleNamespace(prompt_tokens=7, completion_tokens=3)

    assert chat_usage(usage) == Usage(input=7, cache_read=0, cache_write=0, output=3)
    assert chat_usage(SimpleNamespace(prompt_tokens=7)) is None


@pytest.mark.parametrize(
    ("finish", "said"),
    [("length", "stopped before finishing"), ("content_filter", "declined to answer")],
)
async def test_a_reply_that_does_not_finish_raises(finish: str, said: str) -> None:
    llm = _SubQ([_chunk(content="half", finish=finish)])

    with pytest.raises(RuntimeError, match=said):
        await _round(_model(llm), [{"role": "user", "content": "x"}])


async def test_a_stream_that_ends_with_no_finish_raises() -> None:
    llm = _SubQ([_chunk(content="half")])

    with pytest.raises(RuntimeError, match="ended early"):
        await _round(_model(llm), [{"role": "user", "content": "x"}])


async def test_a_structured_call_sends_its_format_and_ceiling() -> None:
    llm = _SubQ([_chunk(content='{"a": 1}', finish="stop")])
    structured = Structured(
        name="answer",
        schema={"type": "object", "properties": {"a": {"type": "integer"}}},
        max_tokens=500,
    )

    events = await _round(_model(llm), [{"role": "user", "content": "x"}], structured=structured)

    assert events == [TextDelta('{"a": 1}'), RoundDone([])]
    [request] = llm.requests
    assert request["max_tokens"] == 500
    assert request["tool_choice"] == "none"
    assert request["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "answer",
            "schema": structured.schema,
            "strict": True,
        },
    }


async def test_a_model_with_no_cache_key_sends_none() -> None:
    llm = _SubQ([_chunk(content="ok", finish="stop")])

    await _round(_model(llm, cache_key=None), [{"role": "user", "content": "x"}])

    assert llm.requests[0]["prompt_cache_key"] is None
