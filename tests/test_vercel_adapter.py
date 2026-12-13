"""The Vercel adapter and the model over it: AI Gateway Chat Completions, its stream,
and its usage."""

import json
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from openai import AsyncOpenAI, omit

from app.adapters.vercel_adp import VercelAdapterClass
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

    for name in (
        "Gemini 3.6 Flash",
        "Kimi K2.5",
        "DeepSeek V4 Pro",
        "Savant 1.4 (Vercel)",
    ):
        await adapter.stream_completion(model=name, messages=[])

    assert [request["model"] for request in completions.calls] == [
        "google/gemini-3.6-flash",
        "moonshotai/kimi-k2.5",
        "deepseek/deepseek-v4-pro",
        "subquadratic/subq-savant-1.4",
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


class _Gateway:
    """The adapter: each call plays the next scripted stream, and is written down."""

    def __init__(self, *streams: list[Any]) -> None:
        self._streams = list(streams)
        self.requests: list[dict[str, Any]] = []
        self.streams: list[_Stream] = []

    async def stream_completion(self, **request: Any) -> _Stream:
        self.requests.append(request)
        self.streams.append(_Stream(self._streams.pop(0)))
        return self.streams[-1]


def _model(llm: _Gateway, *tools: ToolSpec) -> Any:
    return model_for(cast("VercelAdapterClass", llm), "Gemini 3.6 Flash", tools)


async def _round(model: Any, items: list[Item], **round: Any) -> list[Any]:
    round.setdefault("think", False)
    return [event async for event in model.round(items, instructions="Be brief.", **round)]


async def test_a_reply_streams_its_text_and_keeps_reasoning_off_the_text() -> None:
    llm = _Gateway(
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
                    type="reasoning", model="Gemini 3.6 Flash", text="thinking first", block={}
                )
            ],
        ),
    ]
    [request] = llm.requests
    # The model layer names the model as the app does; the adapter maps it to the
    # gateway's id.
    assert request["model"] == "Gemini 3.6 Flash"
    assert request["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "hello"},
    ]
    # The least this model can think, since the caller did not ask for more.
    assert request["reasoning_effort"] == "minimal"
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
    llm = _Gateway([_chunk(content="ok", finish="stop")])

    await _round(_model(llm), [{"role": "user", "content": "x"}], think=True)

    assert llm.requests[0]["reasoning_effort"] == "low"


@pytest.mark.parametrize(
    ("level", "effort"), [("low", "minimal"), ("medium", "low"), ("high", "high"), ("max", "xhigh")]
)
async def test_a_gems_level_is_asked_of_the_gateway_model(level: str, effort: str) -> None:
    llm = _Gateway([_chunk(content="ok", finish="stop")])

    await _round(_model(llm), [{"role": "user", "content": "x"}], level=level)

    assert llm.requests[0]["reasoning_effort"] == effort


@pytest.mark.parametrize(
    ("named", "quiet"),
    [
        ("Gemini 3.6 Flash", "minimal"),
        ("Kimi K2.5", "none"),
        ("DeepSeek V4 Pro", "none"),
        ("Savant 1.4 (Vercel)", "low"),
    ],
)
async def test_each_model_is_asked_to_think_as_little_as_it_can(
    named: Any, quiet: str
) -> None:
    llm = _Gateway([_chunk(content="ok", finish="stop")])

    model = model_for(cast("VercelAdapterClass", llm), named, [])
    async for _ in model.round([{"role": "user", "content": "x"}], instructions="", think=False):
        pass

    assert llm.requests[0]["reasoning_effort"] == quiet


async def test_a_tool_call_is_built_from_its_pieces_and_started_once() -> None:
    llm = _Gateway(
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
    llm = _Gateway([_chunk(content="ok", finish="stop"), _usage_chunk(usage)])

    events = await _round(_model(llm), [{"role": "user", "content": "x"}])

    counted = Usage(input=60, cache_read=40, cache_write=0, output=20, thinking=5)
    assert events[-1] == RoundDone([], counted)
    assert chat_usage(usage) == counted


@pytest.mark.parametrize(
    ("finish", "said"),
    [("length", "stopped before finishing"), ("content_filter", "declined to answer")],
)
async def test_a_reply_that_does_not_finish_raises(finish: str, said: str) -> None:
    llm = _Gateway([_chunk(content="half", finish=finish)])

    with pytest.raises(RuntimeError, match=said):
        await _round(_model(llm), [{"role": "user", "content": "x"}])


async def test_a_stream_that_ends_with_no_finish_raises() -> None:
    llm = _Gateway([_chunk(content="half")])

    with pytest.raises(RuntimeError, match="ended early"):
        await _round(_model(llm), [{"role": "user", "content": "x"}])


async def test_a_structured_call_sends_its_format_and_ceiling() -> None:
    llm = _Gateway([_chunk(content='{"a": 1}', finish="stop")])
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


def test_the_history_is_sent_as_chat_messages_as_it_is_for_subq() -> None:
    items: list[Item] = [
        {"role": "user", "content": "hello"},
        {"role": "developer", "content": "it is 9:00"},
        {"type": "function_call", "call_id": "call_1", "name": "look_up", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_1", "output": ""},
    ]

    assert to_chat_messages(items, "Kimi K2.5") == [
        {"role": "user", "content": "hello"},
        {"role": "system", "content": "it is 9:00"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "look_up", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "No output."},
    ]


# ---- through the real SDK


class _ReplyBody(httpx.AsyncByteStream):
    """A streamed Chat Completions reply, as the gateway sends it: server-sent events."""

    def __init__(self, chunks: list[dict[str, Any]]) -> None:
        self._chunks = chunks

    async def __aiter__(self) -> Any:
        for chunk in self._chunks:
            yield f"data: {json.dumps(chunk)}\n\n".encode()
        yield b"data: [DONE]\n\n"

    async def aclose(self) -> None:
        pass


def _sse(
    *,
    content: str | None = None,
    finish: str | None = None,
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    """One chunk of the gateway's stream: a piece of the reply, its end, or its usage."""
    choices = (
        []
        if usage is not None
        else [
            {
                "index": 0,
                "delta": {} if content is None else {"content": content},
                "finish_reason": finish,
            }
        ]
    )
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "subquadratic/subq-savant-1.4",
        "choices": choices,
        "usage": usage,
    }


async def test_a_reply_through_the_real_sdk_reads_the_gateway_s_stream() -> None:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_ReplyBody(
                [
                    _sse(content="Hi"),
                    _sse(content=" there."),
                    _sse(finish="stop"),
                    _sse(usage={"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}),
                ]
            ),
        )

    # The real OpenAI SDK, as Vercel's docs say to use it: only the base URL changed.
    client = AsyncOpenAI(
        api_key="test",
        base_url="https://ai-gateway.vercel.sh/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)),
    )
    adapter = VercelAdapterClass()
    adapter._client = client
    try:
        model = model_for(adapter, "Savant 1.4 (Vercel)", [])
        events = [
            event
            async for event in model.round(
                [{"role": "user", "content": "hello"}], instructions="Be brief.", think=False
            )
        ]
    finally:
        await client.close()

    assert events == [
        TextDelta("Hi"),
        TextDelta(" there."),
        RoundDone([], Usage(input=12, cache_read=0, cache_write=0, output=4)),
    ]
    [request] = sent
    body = json.loads(request.content)
    assert body["model"] == "subquadratic/subq-savant-1.4"
    assert body["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "hello"},
    ]
    assert body["reasoning_effort"] == "low"
    assert body["stream"] is True
