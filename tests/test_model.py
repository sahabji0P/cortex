"""The model behind a conversation: choosing a provider, and the Anthropic side.

The OpenAI side is covered by `test_voice_conversation`, which runs every scenario
through it.
"""

import asyncio
import contextlib
import json
from types import SimpleNamespace
from typing import cast

import httpx
import pytest
from anthropic import AsyncAnthropic, omit
from openai import AsyncOpenAI

from app.adapters.anthropic_adp import AnthropicAdapterClass
from app.adapters.openai_adp import OpenAIAdapterClass
from app.adapters.subq_adp import SubQAdapterClass
from app.adapters.vercel_adp import VercelAdapterClass
from app.entities import model_recovery, voice_ent
from app.entities.model import (
    SEARCH_TOOL,
    CallStarted,
    Item,
    Model,
    ModelCall,
    Reasoning,
    RoundDone,
    Structured,
    TextDelta,
    Thinking,
    ToolSpec,
    Usage,
    model_for,
    own_instructions,
    provider_of,
    to_input,
    to_messages,
    tools_declared,
)
from app.entities.voice_ent import VoiceConversation, VoiceEntityClass
from tests.test_voice_conversation import (
    _DELAY,
    _GEM,
    _STT,
    _TTS,
    _Clock,
    _read_until,
    _Search,
)

_SEARCH = ToolSpec(
    name="web_search",
    description="Search the web.",
    parameters={
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
        "additionalProperties": False,
    },
)


def _text(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


def _call_starts(name: str = "web_search") -> SimpleNamespace:
    block = SimpleNamespace(type="tool_use", name=name)
    return SimpleNamespace(type="content_block_start", content_block=block)


def _final(*calls: tuple[str, str], stop_reason: str | None = None) -> SimpleNamespace:
    """The finished message: one `tool_use` block per (id, query) given."""
    content = [
        SimpleNamespace(type="tool_use", id=call_id, name="web_search", input={"query": query})
        for call_id, query in calls
    ]
    return SimpleNamespace(
        content=content, stop_reason=stop_reason or ("tool_use" if calls else "end_turn")
    )


class _Stream:
    def __init__(self, script: list[SimpleNamespace]) -> None:
        self._script = script
        self.closed = False

    async def __aenter__(self) -> "_Stream":
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True

    async def __aiter__(self):
        for step in self._script[:-1]:
            if isinstance(step, asyncio.Event):
                await step.wait()
            else:
                yield step

    async def get_final_message(self) -> SimpleNamespace:
        return self._script[-1]


class _Claude:
    """The Anthropic adapter: each call plays the next scripted stream, ending in its message."""

    def __init__(self, *rounds: list) -> None:
        self._rounds = list(rounds)
        self.requests: list[dict] = []
        self.streams: list[_Stream] = []

    def stream_message(self, **request) -> _Stream:
        self.requests.append(request)
        self.streams.append(_Stream(self._rounds.pop(0)))
        return self.streams[-1]


def _conversation(llm: _Claude, model: str = "Haiku 5.5", search: _Search | None = None):
    stt, tts, clock = _STT(), _TTS(), _Clock()
    conversation = VoiceConversation(
        stt=stt, tts=tts, llm=llm, search=search or _Search(), gem=_GEM, model=model, clock=clock
    )
    return conversation, stt, clock


# ---- translating the history


def test_the_history_becomes_alternating_messages_of_blocks() -> None:
    history: list[Item] = [
        {"role": "user", "content": "Who won the race?"},
        {"role": "assistant", "content": "Let me check."},
        {"type": "function_call", "call_id": "c1", "name": "web_search", "arguments": '{"q": 1}'},
        {"type": "function_call_output", "call_id": "c1", "output": "Norris won."},
        {"role": "assistant", "content": "Norris…"},
        {"role": "developer", "content": "You were interrupted there."},
        {"role": "user", "content": "And second?"},
    ]

    assert to_messages(history) == [
        {"role": "user", "content": [{"type": "text", "text": "Who won the race?"}]},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Let me check."},
                {"type": "tool_use", "id": "c1", "name": "web_search", "input": {"q": 1}},
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "Norris won."}],
        },
        {"role": "assistant", "content": [{"type": "text", "text": "Norris…"}]},
        {
            "role": "user",
            "content": [
                # Our own note travels on the user side, marked as not the user's words.
                {"type": "text", "text": "<note>You were interrupted there.</note>"},
                {"type": "text", "text": "And second?"},
            ],
        },
    ]


def test_each_call_of_a_round_is_followed_directly_by_its_own_result() -> None:
    history: list[Item] = [
        {"role": "user", "content": "Compare them."},
        {"type": "function_call", "call_id": "c1", "name": "web_search", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": "one"},
        {"type": "function_call", "call_id": "c2", "name": "web_search", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c2", "output": ""},
    ]

    roles = [message["role"] for message in to_messages(history)]
    assert roles == ["user", "assistant", "user", "assistant", "user"]
    last = cast("list[dict]", to_messages(history)[-1]["content"])
    # An empty result is not accepted, so it is given words.
    assert last == [{"type": "tool_result", "tool_use_id": "c2", "content": "No output."}]


def test_a_longer_history_starts_with_the_whole_of_the_shorter_one() -> None:
    history: list[Item] = [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi."},
        {"role": "developer", "content": "A note."},
    ]
    before = to_messages(history)
    after = to_messages([*history, {"role": "user", "content": "More"}])

    assert after[:-1] == before[:-1]
    grown = cast("list[dict]", after[-1]["content"])
    assert grown[:-1] == before[-1]["content"]


_THINKING: Item = {
    "type": "reasoning",
    "model": "Sonnet 5.5",
    "text": "Hm.",
    "block": {"type": "thinking", "thinking": "Hm.", "signature": "sig-1"},
}


def test_reasoning_opens_the_assistant_message_it_belongs_to() -> None:
    history: list[Item] = [
        {"role": "user", "content": "hi"},
        _THINKING,
        {"role": "assistant", "content": "Hello."},
    ]

    assert to_messages(history, model="Sonnet 5.5") == [
        {"role": "user", "content": [{"type": "text", "text": "hi"}]},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "Hm.", "signature": "sig-1"},
                {"type": "text", "text": "Hello."},
            ],
        },
    ]
    # Another model never sees it: thinking sent back to one that did not write it is
    # refused.
    assert to_messages(history, model="Opus 5.5") == [
        {"role": "user", "content": [{"type": "text", "text": "hi"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "Hello."}]},
    ]
    # A user-side item cannot carry it, so it is dropped.
    assert to_messages([_THINKING, {"role": "user", "content": "hi"}], model="Sonnet 5.5") == [
        {"role": "user", "content": [{"type": "text", "text": "hi"}]}
    ]


def test_a_reasoning_block_is_sent_back_to_openai_only_for_its_own_model() -> None:
    reasoning: Item = {
        "type": "reasoning",
        "model": "6 Luna",
        "text": "Checked.",
        "block": {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "x"},
    }

    assert to_input([reasoning], {}, "6 Luna") == [reasoning["block"]]
    assert to_input([reasoning], {}, "6.1 Terra") == []
    # A block that cannot be replayed is left out, whatever model it names.
    assert to_input([{**reasoning, "block": {}}], {}, "6 Luna") == []


# ---- one model call


async def test_a_round_is_sent_as_a_messages_request_and_read_back_as_events() -> None:
    llm = _Claude([_text("Let me "), _text("check."), _call_starts(), _final(("toolu_1", "f1"))])
    model = model_for(cast("AnthropicAdapterClass", llm), "Sonnet 5.5", [_SEARCH])

    events = [
        event
        async for event in model.round(
            [{"role": "user", "content": "Who won?"}],
            instructions="Be brief.\n",
            think=True,
        )
    ]

    assert events == [
        TextDelta("Let me "),
        TextDelta("check."),
        CallStarted("web_search"),
        RoundDone([ModelCall("toolu_1", "web_search", json.dumps({"query": "f1"}))]),
    ]
    (request,) = llm.requests
    assert request["model"] == "Sonnet 5.5"
    assert request["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "Who won?"}]}
    ]
    # The instructions go out as given. The line about notes is the caller's to add.
    assert request["system"] == "Be brief.\n"
    assert "<note>" in model.own_instructions
    # The thinking setting is fixed for the model: asking to think does not change it.
    assert request["thinking"] == {"type": "between_tools"}
    assert request["tool_choice"] == {"type": "auto"}
    assert request["cache_control"] == {"type": "ephemeral"}
    (tool,) = request["tools"]
    assert tool["name"] == "web_search"
    assert tool["strict"] is True
    assert tool["input_schema"] == _SEARCH.parameters
    assert llm.streams[0].closed


async def test_anthropic_thinking_is_captured_and_replayed_only_to_its_own_model() -> None:
    thinking = SimpleNamespace(type="thinking", thinking="Look it up.", signature="sig-1")
    redacted = SimpleNamespace(type="redacted_thinking", data="opaque")
    final = _final(("toolu_1", "who won"))
    final.content = [thinking, redacted, *final.content]
    llm = _Claude([final], [_final()], [_final()])
    model = model_for(cast("AnthropicAdapterClass", llm), "Sonnet 5.5", [_SEARCH])
    other = model_for(cast("AnthropicAdapterClass", llm), "Opus 5.5", [_SEARCH])

    events = [
        event
        async for event in model.round(
            [{"role": "user", "content": "Who won?"}], instructions="", think=False
        )
    ]

    done = events[-1]
    assert isinstance(done, RoundDone)
    assert done.reasoning == [
        Reasoning(
            type="reasoning",
            model="Sonnet 5.5",
            text="Look it up.",
            block={"type": "thinking", "thinking": "Look it up.", "signature": "sig-1"},
        ),
        Reasoning(
            type="reasoning",
            model="Sonnet 5.5",
            text="",
            block={"type": "redacted_thinking", "data": "opaque"},
        ),
    ]
    history: list[Item] = [
        {"role": "user", "content": "Who won?"},
        *done.reasoning,
        {"type": "function_call", "call_id": "toolu_1", "name": "web_search", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "toolu_1", "output": "Norris."},
    ]
    async for _ in model.round(history, instructions="", think=False):
        pass
    async for _ in other.round(history, instructions="", think=False):
        pass

    same, different = llm.requests[1], llm.requests[2]
    assistant = cast("list[dict]", same["messages"][1]["content"])
    assert assistant[0] == {
        "type": "thinking",
        "thinking": "Look it up.",
        "signature": "sig-1",
    }
    assert assistant[1] == {"type": "redacted_thinking", "data": "opaque"}
    assert assistant[2]["type"] == "tool_use"
    # The other model gets the call, and none of the thinking behind it.
    assert [block["type"] for block in different["messages"][1]["content"]] == ["tool_use"]


async def test_thinking_of_a_round_with_two_calls_is_kept_as_text_but_not_replayed() -> None:
    thinking = SimpleNamespace(type="thinking", thinking="Compare them.", signature="sig-1")
    final = _final(("toolu_1", "one"), ("toolu_2", "two"))
    final.content = [thinking, *final.content]
    llm = _Claude([final], [_final()])
    model = model_for(cast("AnthropicAdapterClass", llm), "Sonnet 5.5", [_SEARCH])

    events = [
        event
        async for event in model.round(
            [{"role": "user", "content": "Compare."}], instructions="", think=False
        )
    ]

    done = events[-1]
    assert isinstance(done, RoundDone)
    # What it said is kept, for the log, but the block cannot be put back in one place:
    # the round's two calls are sent as two messages.
    assert done.reasoning == [
        Reasoning(type="reasoning", model="Sonnet 5.5", text="Compare them.", block={})
    ]
    history: list[Item] = [
        {"role": "user", "content": "Compare."},
        *done.reasoning,
        {"type": "function_call", "call_id": "toolu_1", "name": "web_search", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "toolu_1", "output": "one"},
        {"type": "function_call", "call_id": "toolu_2", "name": "web_search", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "toolu_2", "output": "two"},
    ]
    async for _ in model.round(history, instructions="", think=False):
        pass

    assert "thinking" not in json.dumps(llm.requests[1]["messages"])


def _round_of_calls(count: int, name: str = "web_search") -> list[Item]:
    """A question, then a round of `count` calls, each followed by its own result."""
    history: list[Item] = [{"role": "user", "content": "Look them all up."}]
    for number in range(count):
        history.append(
            {"type": "function_call", "call_id": f"c{number}", "name": name, "arguments": "{}"}
        )
        history.append(
            {"type": "function_call_output", "call_id": f"c{number}", "output": f"r{number}"}
        )
    return history


def _marked(request: dict) -> list[int]:
    """Where a request's blocks carry a cache mark of their own, counted from the end."""
    blocks = [block for message in request["messages"] for block in message["content"]]
    return [len(blocks) - 1 - at for at, block in enumerate(blocks) if "cache_control" in block]


@pytest.mark.parametrize(
    ("history", "marked"),
    [
        # Twelve calls in one round are 24 blocks after the question: further back than
        # the provider looks from the end for what the request before cached.
        (_round_of_calls(12), [18]),
        # A request of 18 blocks or fewer has only the mark at its end.
        (_round_of_calls(8), []),
        (_round_of_calls(9)[1:], []),  # 18 blocks: nine calls, no question
        # 19 blocks (the question too): the mark goes on the first block.
        (_round_of_calls(9), [18]),
    ],
)
async def test_a_request_of_more_than_eighteen_blocks_gets_a_second_cache_mark(
    history: list[Item], marked: list[int]
) -> None:
    llm = _Claude([_final()])
    model = model_for(cast("AnthropicAdapterClass", llm), "Haiku 5.5", [_SEARCH])

    async for _ in model.round(history, instructions="", think=False):
        pass

    (request,) = llm.requests
    assert _marked(request) == marked
    assert request["cache_control"] == {"type": "ephemeral"}


async def test_a_cache_mark_never_lands_on_replayed_thinking_or_changes_it() -> None:
    reasoning: Item = {
        "type": "reasoning",
        "model": "Haiku 5.5",
        "text": "Let me think.",
        "block": {"type": "thinking", "thinking": "Let me think.", "signature": "sig-1"},
    }
    # 20 blocks: the thinking one is 19 from the end, where the far mark looks first.
    history: list[Item] = [
        {"role": "user", "content": "Look them up."},
        reasoning,
        *[
            item
            for number in range(9)
            for item in (
                {
                    "type": "function_call",
                    "call_id": f"c{number}",
                    "name": "web_search",
                    "arguments": "{}",
                },
                {"type": "function_call_output", "call_id": f"c{number}", "output": "r"},
            )
        ],
    ]
    llm = _Claude([_final()])
    model = model_for(cast("AnthropicAdapterClass", llm), "Haiku 5.5", [_SEARCH])

    async for _ in model.round(history, instructions="", think=False):
        pass

    (request,) = llm.requests
    blocks = [block for message in request["messages"] for block in message["content"]]
    assert len(blocks) == 20
    thinking = blocks[1]
    assert thinking["type"] == "thinking"
    # A copy is sent: the mark goes past it, onto the block before.
    assert thinking is not reasoning["block"]
    assert "cache_control" not in thinking
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    # The history's own block is untouched: it had no mark before, and has none after.
    assert reasoning["block"] == {
        "type": "thinking",
        "thinking": "Let me think.",
        "signature": "sig-1",
    }


def _reads_cache(request: dict, added: int) -> bool:
    """Whether the request finds what the one before cached at its end, `added` blocks
    back: each mark looks at its own block and the 19 before it."""
    return any(mark <= added <= mark + 19 for mark in [0, *_marked(request)])


async def test_the_two_marks_reach_back_thirty_seven_blocks_without_a_gap() -> None:
    llm = _Claude([_final()])
    model = model_for(cast("AnthropicAdapterClass", llm), "Haiku 5.5", [_SEARCH])

    async for _ in model.round(_round_of_calls(19), instructions="", think=False):
        pass

    (request,) = llm.requests
    assert all(_reads_cache(request, added) for added in range(38))
    assert not _reads_cache(request, 38)


async def test_the_second_cache_mark_passes_over_a_result_that_loads_tools() -> None:
    found = ToolSpec(
        name="tracker__close",
        description="Close an issue.",
        parameters={"type": "object", "properties": {}},
        deferred=True,
    )
    search = ToolSpec(name=SEARCH_TOOL, description="Find tools.", parameters={"type": "object"})
    # The search's result is the block 18 before the end: 9 calls with results follow it.
    history: list[Item] = [
        {"role": "user", "content": "Close it."},
        {"type": "function_call", "call_id": "s1", "name": SEARCH_TOOL, "arguments": "{}"},
        {
            "type": "function_call_output",
            "call_id": "s1",
            "output": json.dumps({"tools": ["tracker__close"]}),
        },
        *_round_of_calls(9, "tracker__close")[1:],
    ]
    llm = _Claude([_final()])
    model = model_for(cast("AnthropicAdapterClass", llm), "Haiku 5.5", [found, search])

    async for _ in model.round(history, instructions="", think=False):
        pass

    (request,) = llm.requests
    # The mark goes on the search's call, the block before its result.
    assert _marked(request) == [19]
    blocks = [block for message in request["messages"] for block in message["content"]]
    assert blocks[-19]["type"] == "tool_result"
    assert isinstance(blocks[-19]["content"], list)
    assert blocks[-20]["type"] == "tool_use"


@pytest.mark.parametrize(
    ("stop_reason", "message"),
    [
        ("refusal", "declined to answer"),
        ("max_tokens", "stopped before finishing"),
        ("model_context_window_exceeded", "stopped before finishing"),
        ("pause_turn", "stopped before finishing"),
        # A stream that broke off between events: no reason was ever given.
        (None, "stopped before finishing"),
    ],
)
async def test_a_round_that_is_refused_or_cut_off_raises(
    stop_reason: str | None, message: str
) -> None:
    final = _final(("toolu_1", "f1"))
    final.stop_reason = stop_reason
    llm = _Claude([_text("I"), final])
    model = model_for(cast("AnthropicAdapterClass", llm), "Haiku 5.5", [_SEARCH])

    with pytest.raises(RuntimeError, match=message):
        async for _ in model.round(
            [{"role": "user", "content": "hi"}], instructions="", think=False
        ):
            pass


@pytest.mark.parametrize(
    ("name", "thinking", "output_config"),
    [
        ("Haiku 5.5", {"type": "disabled"}, omit),
        ("Sonnet 5.5", {"type": "between_tools"}, omit),
        # Opus 5.5 cannot have its thinking turned off: it is asked for as little as it can do.
        ("Opus 5.5", omit, {"effort": "low"}),
    ],
)
async def test_each_anthropic_model_is_asked_to_think_as_little_as_it_can(
    name: str, thinking: object, output_config: object
) -> None:
    llm = _Claude([_text("Paris."), _final()])
    model = model_for(cast("AnthropicAdapterClass", llm), name, [_SEARCH])

    async for _ in model.round([{"role": "user", "content": "hi"}], instructions="", think=True):
        pass

    (request,) = llm.requests
    assert request["model"] == name
    assert request["thinking"] == thinking
    assert request["output_config"] == output_config


@pytest.mark.parametrize(
    ("name", "least", "least_effort"),
    [
        ("Haiku 5.5", {"type": "disabled"}, omit),
        ("Sonnet 5.5", {"type": "between_tools"}, omit),
        ("Opus 5.5", omit, {"effort": "low"}),
    ],
)
@pytest.mark.parametrize("level", ["low", "medium", "high", "max"])
async def test_a_gems_level_is_asked_of_an_anthropic_model(
    name: str, level: Thinking, least: object, least_effort: object
) -> None:
    llm = _Claude([_text("Paris."), _final()])
    model = model_for(cast("AnthropicAdapterClass", llm), name, [_SEARCH])

    async for _ in model.round(
        [{"role": "user", "content": "hi"}],
        instructions="",
        think=False,
        level=level,
    ):
        pass

    (request,) = llm.requests
    if level == "low":
        assert request["thinking"] == least
        assert request["output_config"] == least_effort
    else:
        assert request["thinking"] == {"type": "adaptive", "display": "summarized"}
        assert request["output_config"] == {"effort": level}


class _OpenAI:
    """The OpenAI adapter: every call says one word, then gives the next scripted output
    (none once they run out) with `usage`, and is written down."""

    def __init__(self, *outputs: list[SimpleNamespace], usage: object = None) -> None:
        self.requests: list[dict] = []
        self._outputs = list(outputs)
        self._usage = usage

    async def stream_response(self, **request):
        self.requests.append(request)
        output = self._outputs.pop(0) if self._outputs else []

        async def stream():
            yield SimpleNamespace(type="response.output_text.delta", delta="Hi.")
            for item in output:
                yield SimpleNamespace(type="response.output_item.added", item=item)
            yield SimpleNamespace(
                type="response.completed",
                response=SimpleNamespace(output=output, usage=self._usage),
            )

        return stream()


@pytest.mark.parametrize(
    ("name", "normally", "asked_to_think"),
    [
        ("6 Luna", "none", "low"),
        ("6.1 Terra", "none", "low"),
        # 6.1 Sol cannot run without thinking.
        ("6.1 Sol", "low", "low"),
    ],
)
async def test_each_openai_model_is_called_by_name_and_thinks_only_as_much_as_it_must(
    name: str, normally: str, asked_to_think: str
) -> None:
    llm = _OpenAI()
    model = model_for(cast("OpenAIAdapterClass", llm), name, [_SEARCH])

    for think in (False, True):
        async for _ in model.round(
            [{"role": "user", "content": "hi"}], instructions="", think=think
        ):
            pass

    assert [request["model"] for request in llm.requests] == [name, name]
    assert [request["reasoning"]["effort"] for request in llm.requests] == [
        normally,
        asked_to_think,
    ]


@pytest.mark.parametrize(
    ("name", "least"), [("6 Luna", "none"), ("6.1 Terra", "none"), ("6.1 Sol", "low")]
)
@pytest.mark.parametrize("level", ["low", "medium", "high", "max"])
async def test_a_gems_level_is_asked_of_an_openai_model(
    name: str, least: str, level: Thinking
) -> None:
    llm = _OpenAI()
    model = model_for(cast("OpenAIAdapterClass", llm), name, [_SEARCH])

    async for _ in model.round(
        [{"role": "user", "content": "hi"}],
        instructions="",
        think=False,
        level=level,
    ):
        pass

    assert llm.requests[0]["reasoning"]["effort"] == (least if level == "low" else level)


@pytest.mark.parametrize(("level", "effort"), [("low", "low"), ("high", "high"), ("max", "max")])
async def test_a_pending_search_sets_a_minimum_effort(level: Thinking, effort: str) -> None:
    llm = _OpenAI()
    model = model_for(cast("OpenAIAdapterClass", llm), "6 Luna", [_SEARCH])

    async for _ in model.round(
        [{"role": "user", "content": "hi"}], instructions="", think=True, level=level
    ):
        pass

    assert llm.requests[0]["reasoning"]["effort"] == effort


async def test_openai_reasoning_is_captured_with_its_encrypted_block() -> None:
    item = SimpleNamespace(
        type="reasoning",
        id="rs_1",
        summary=[SimpleNamespace(type="summary_text", text="Checked the date.")],
        content=[SimpleNamespace(type="reasoning_text", text="It is Sunday.")],
        encrypted_content="enc-1",
    )
    model = model_for(cast("OpenAIAdapterClass", _OpenAI([item])), "6 Luna", [])

    events = await _one_round(model)

    assert events[-1] == RoundDone(
        [],
        reasoning=[
            Reasoning(
                type="reasoning",
                model="6 Luna",
                text="Checked the date.\n\nIt is Sunday.",
                block={
                    "type": "reasoning",
                    "id": "rs_1",
                    "summary": [{"type": "summary_text", "text": "Checked the date."}],
                    "encrypted_content": "enc-1",
                },
            )
        ],
    )


async def test_openai_reasoning_without_encrypted_content_has_no_block_to_replay() -> None:
    item = SimpleNamespace(
        type="reasoning", id="rs_2", summary=[], content=None, encrypted_content=None
    )
    model = model_for(cast("OpenAIAdapterClass", _OpenAI([item])), "6 Luna", [])

    events = await _one_round(model)

    assert events[-1] == RoundDone(
        [],
        reasoning=[Reasoning(type="reasoning", model="6 Luna", text="", block={})],
    )


_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"done": {"type": "array", "items": {"type": "string"}}},
    "required": ["done"],
    "additionalProperties": False,
}
_STRUCTURED = Structured(name="summary", schema=_SCHEMA, max_tokens=32_000)


async def test_openai_asks_for_encrypted_reasoning_only_on_a_reply() -> None:
    llm = _OpenAI()
    model = model_for(cast("OpenAIAdapterClass", llm), "6 Luna", [])

    for structured in (None, _STRUCTURED):
        async for _ in model.round(
            [{"role": "user", "content": "hi"}],
            instructions="",
            think=False,
            structured=structured,
        ):
            pass

    reply, written = llm.requests
    assert reply["include"] == ["reasoning.encrypted_content"]
    # A structured call is a new chain, with no reasoning to send back.
    assert "include" not in written


# A history in which a search loaded a deferred tool, and the tool was called.
_DEFERRED = ToolSpec(
    name="weather",
    description="The weather in a city.",
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
    deferred=True,
)
_LOOKUP = ToolSpec(
    name=SEARCH_TOOL,
    description="Find a tool.",
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
)
_SEARCHED: list[Item] = [
    {"role": "user", "content": "weather in Pune?"},
    {"type": "function_call", "call_id": "s1", "name": SEARCH_TOOL, "arguments": "{}"},
    {"type": "function_call_output", "call_id": "s1", "output": '{"tools": ["weather"]}'},
    {"type": "function_call", "call_id": "c1", "name": "weather", "arguments": "{}"},
    {"type": "function_call_output", "call_id": "c1", "output": "31C"},
]


async def test_a_structured_anthropic_round_writes_to_a_schema_with_no_tool_use_or_marks() -> None:
    llm = _Claude([_text('{"done": []}'), _final()])
    model = model_for(cast("AnthropicAdapterClass", llm), "Haiku 5.5", [_SEARCH])

    async for _ in model.round(
        [{"role": "user", "content": "hi"}],
        instructions="Ours.",
        think=False,
        structured=_STRUCTURED,
    ):
        pass

    (request,) = llm.requests
    assert request["system"] == "Ours."
    assert request["max_tokens"] == 32_000
    assert request["output_config"] == {"format": {"type": "json_schema", "schema": _SCHEMA}}
    assert request["tool_choice"] == {"type": "none"}
    # A history with no search loading a tool needs no tools.
    assert request["tools"] == []
    # Nothing is marked for a cache: not the request, not a block far back.
    assert "cache_control" not in request
    assert not any(
        "cache_control" in block for message in request["messages"] for block in message["content"]
    )


async def test_a_structured_round_keeps_opus_thinking_as_little_as_it_can() -> None:
    llm = _Claude([_text('{"done": []}'), _final()])
    model = model_for(cast("AnthropicAdapterClass", llm), "Opus 5.5", [_SEARCH])

    async for _ in model.round(
        [{"role": "user", "content": "hi"}], instructions="", think=False, structured=_STRUCTURED
    ):
        pass

    assert llm.requests[0]["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": _SCHEMA},
    }


async def test_a_structured_anthropic_round_is_told_of_the_tools_when_a_search_loaded_one() -> None:
    llm = _Claude([_text('{"done": []}'), _final()])
    model = model_for(cast("AnthropicAdapterClass", llm), "Haiku 5.5", [_LOOKUP, _DEFERRED])

    async for _ in model.round(_SEARCHED, instructions="", think=False, structured=_STRUCTURED):
        pass

    (request,) = llm.requests
    assert [tool["name"] for tool in request["tools"]] == [SEARCH_TOOL, "weather"]
    assert request["tool_choice"] == {"type": "none"}


def test_which_histories_need_the_tools_told() -> None:
    names = {SEARCH_TOOL, "weather"}
    plain_calls = _SEARCHED[:1] + _SEARCHED[3:]
    found_nothing: list[Item] = [
        *_SEARCHED[:2],
        {"type": "function_call_output", "call_id": "s1", "output": "the search failed"},
    ]

    assert tools_declared("Anthropic", _SEARCHED, names)
    # Calls and results alone are taken with no tools declared (measured on Haiku 5.5
    # and Sonnet 5.5); a search's result that loads a tool is not.
    assert not tools_declared("Anthropic", plain_calls, names)
    assert not tools_declared("Anthropic", found_nothing, names)
    assert not tools_declared("Anthropic", _SEARCHED, {SEARCH_TOOL})
    # Not measured on OpenAI: it is always told of them.
    assert tools_declared("OpenAI", [{"role": "user", "content": "hi"}], names)


async def test_a_structured_openai_round_writes_to_a_strict_schema_with_tool_use_off() -> None:
    openai = _OpenAI()
    model = model_for(cast("OpenAIAdapterClass", openai), "6 Luna", [_SEARCH])

    for structured in (None, _STRUCTURED):
        async for _ in model.round(
            [{"role": "user", "content": "hi"}],
            instructions="",
            think=False,
            structured=structured,
        ):
            pass

    reply, written = openai.requests
    assert (reply["tool_choice"], written["tool_choice"]) == ("auto", "none")
    assert "text" not in reply
    assert written["text"] == {
        "format": {"type": "json_schema", "name": "summary", "schema": _SCHEMA, "strict": True}
    }
    # No ceiling is sent to this provider, and it is told of the same tools.
    assert "max_output_tokens" not in written
    assert written["tools"] == reply["tools"]


async def test_reasoning_is_never_sent_into_a_structured_call() -> None:
    claude_reasoning: Item = {
        "type": "reasoning",
        "model": "Haiku 5.5",
        "text": "thought",
        "block": {"type": "thinking", "thinking": "thought", "signature": "sig"},
    }
    claude = _Claude([_text('{"done": []}'), _final()])
    claude_model = model_for(cast("AnthropicAdapterClass", claude), "Haiku 5.5", [])
    async for _ in claude_model.round(
        [claude_reasoning, {"role": "user", "content": "hi"}],
        instructions="",
        think=False,
        structured=_STRUCTURED,
    ):
        pass

    openai_reasoning: Item = {
        "type": "reasoning",
        "model": "6 Luna",
        "text": "thought",
        "block": {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "x"},
    }
    openai = _OpenAI()
    openai_model = model_for(cast("OpenAIAdapterClass", openai), "6 Luna", [])
    async for _ in openai_model.round(
        [openai_reasoning, {"role": "user", "content": "hi"}],
        instructions="",
        think=False,
        structured=_STRUCTURED,
    ):
        pass

    # A summary is a new chain: reasoning from the old one is never replayed into it.
    assert "thinking" not in json.dumps(claude.requests[0]["messages"])
    assert all(item.get("type") != "reasoning" for item in openai.requests[0]["input"])


async def test_an_openai_refusal_raises() -> None:
    class _Refusing(_OpenAI):
        async def stream_response(self, **request):
            self.requests.append(request)

            async def stream():
                yield SimpleNamespace(type="response.refusal.delta", delta="I can't.")
                yield SimpleNamespace(
                    type="response.completed", response=SimpleNamespace(output=[])
                )

            return stream()

    model = model_for(cast("OpenAIAdapterClass", _Refusing()), "6 Luna", [])

    with pytest.raises(RuntimeError, match="declined"):
        async for _ in model.round(
            [{"role": "user", "content": "hi"}],
            instructions="",
            think=False,
            structured=_STRUCTURED,
        ):
            pass


def test_what_a_model_needs_in_its_instructions_is_known_by_its_name() -> None:
    openai = model_for(cast("OpenAIAdapterClass", _OpenAI()), "6 Luna", [])
    claude = model_for(cast("AnthropicAdapterClass", _Claude()), "Haiku 5.5", [])
    savant = model_for(SubQAdapterClass(), "Savant 1.4", [])
    gemini = model_for(VercelAdapterClass(), "Gemini 3.6 Flash", [])

    assert own_instructions("6 Luna") == openai.own_instructions == ""
    assert own_instructions("Opus 5.5") == claude.own_instructions != ""
    assert own_instructions("Savant 1.4") == savant.own_instructions == ""
    assert own_instructions("Gemini 3.6 Flash") == gemini.own_instructions == ""


# ---- choosing the provider


def test_a_model_needs_the_adapter_of_its_own_provider() -> None:
    with pytest.raises(TypeError, match="needs the Anthropic adapter"):
        model_for(OpenAIAdapterClass(), "Haiku 5.5", [])
    with pytest.raises(TypeError, match="needs the OpenAI adapter"):
        model_for(AnthropicAdapterClass(), "6 Luna", [])
    with pytest.raises(TypeError, match="needs the SubQ adapter"):
        model_for(OpenAIAdapterClass(), "Savant 1.4", [])
    with pytest.raises(TypeError, match="needs the Vercel adapter"):
        model_for(SubQAdapterClass(), "Kimi K2.5", [])


def test_the_same_model_by_two_ways_is_two_names() -> None:
    # A model reached directly and through the gateway: two names, two providers, so a
    # fallback list may hold both, and each is sent to its own adapter.
    assert provider_of("Savant 1.4") == "SubQ"
    assert provider_of("Savant 1.4 (Vercel)") == "Vercel"


@pytest.mark.parametrize(
    ("named", "configured", "used", "provider"),
    [
        (None, "6 Luna", "6 Luna", "openai"),
        (None, "Sonnet 5.5", "Sonnet 5.5", "anthropic"),
        ("Haiku 5.5", "6 Luna", "Haiku 5.5", "anthropic"),
        ("6 Luna", "Haiku 5.5", "6 Luna", "openai"),
        ("6.1 Terra", "Haiku 5.5", "6.1 Terra", "openai"),
        ("6.1 Sol", "6 Luna", "6.1 Sol", "openai"),
        ("Opus 5.5", "6 Luna", "Opus 5.5", "anthropic"),
        ("Savant 1.4", "6 Luna", "Savant 1.4", "subq"),
        ("Gemini 3.6 Flash", "6 Luna", "Gemini 3.6 Flash", "vercel"),
    ],
)
async def test_a_conversation_is_opened_on_the_gem_s_model_or_the_configured_one(
    monkeypatch: pytest.MonkeyPatch,
    named: str | None,
    configured: str,
    used: str,
    provider: str,
) -> None:
    built: list[tuple[object, str]] = []
    real = model_recovery.model_for

    def spy(llm, name, tools, **rest):
        built.append((llm, name))
        return real(llm, name, tools, **rest)

    monkeypatch.setattr(model_recovery, "model_for", spy)
    monkeypatch.setattr(voice_ent.settings, "voice_model", configured)
    adapters = _adapters(openai_key=True, anthropic_key=True, subq_key=True, vercel_key=True)
    entity = _entity(adapters)

    conversation = (await entity.connect(_GEM.model_copy(update={"model": named}))).open()
    await conversation.close()

    assert built == [(adapters[provider], used)]


def _adapters(
    *, openai_key: bool, anthropic_key: bool, subq_key: bool = False, vercel_key: bool = False
) -> dict[str, object]:
    """Every adapter, each with a client (as if its key were set) or without one."""
    openai, anthropic, subq = OpenAIAdapterClass(), AnthropicAdapterClass(), SubQAdapterClass()
    vercel = VercelAdapterClass()
    if openai_key:
        openai._client = AsyncOpenAI(api_key="test")
    if anthropic_key:
        anthropic._client = AsyncAnthropic(api_key="test")
    if subq_key:
        subq._client = AsyncOpenAI(api_key="test", base_url="https://api.subq.ai/v1")
    if vercel_key:
        vercel._client = AsyncOpenAI(api_key="test", base_url="https://ai-gateway.vercel.sh/v1")
    return {"openai": openai, "anthropic": anthropic, "subq": subq, "vercel": vercel}


def _entity(adapters: dict[str, object]) -> VoiceEntityClass:
    stt = _STT()
    return VoiceEntityClass(
        stt=SimpleNamespace(connect_auto_turns=lambda: _connected(stt)),
        tts=_TTS(),
        openai=adapters["openai"],
        anthropic=adapters["anthropic"],
        subq=adapters["subq"],
        vercel=adapters["vercel"],
        search=_Search(),
    )


async def _connected(stt: _STT) -> _STT:
    return stt


async def test_a_model_whose_provider_has_no_key_is_refused_when_the_conversation_opens() -> None:
    entity = _entity(_adapters(openai_key=True, anthropic_key=False))

    with pytest.raises(LookupError, match="no Anthropic key is set"):
        await entity.connect(_GEM.model_copy(update={"model": "Opus 5.5"}))
    with pytest.raises(LookupError, match="no SubQ key is set"):
        await entity.connect(_GEM.model_copy(update={"model": "Savant 1.4"}))
    with pytest.raises(LookupError, match="no Vercel key is set"):
        await entity.connect(_GEM.model_copy(update={"model": "Kimi K2.5"}))

    conversation = (await entity.connect(_GEM.model_copy(update={"model": "6.1 Terra"}))).open()
    await conversation.close()


def test_the_models_are_listed_in_order_with_whether_each_can_be_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice_ent.settings, "voice_model", "6 Luna")
    entity = _entity(_adapters(openai_key=True, anthropic_key=False))

    listed = [
        (info.provider, info.name, available, default)
        for info, available, default in entity.models()
        if info.listed
    ]

    assert listed == [
        ("OpenAI", "6.1 Terra", True, False),
        ("OpenAI", "6 Luna", True, True),
        ("OpenAI", "6.1 Sol", True, False),
        ("Anthropic", "Opus 5.5", False, False),
        ("Anthropic", "Sonnet 5.5", False, False),
        ("Anthropic", "Haiku 5.5", False, False),
        ("SubQ", "Savant 1.4", False, False),
    ]
    # Vercel's are kept, and answer when asked for by name, but no picker offers them
    # until its gateway account is set up.
    assert [info.name for info, _, _ in entity.models() if info.provider == "Vercel"] == [
        "Gemini 3.6 Flash",
        "Kimi K2.5",
        "DeepSeek V4 Pro",
        "Savant 1.4 (Vercel)",
    ]


def test_a_history_that_opens_with_a_note_still_starts_with_the_user_side() -> None:
    # A conversation in which the assistant speaks first opens with a note of ours.
    messages = to_messages(
        [
            {
                "role": "developer",
                "content": "The user has called you. From here on the conversation is spoken.",
            },
            {"role": "assistant", "content": "Hi, how can I help?"},
            {"role": "user", "content": "capital of France?"},
        ]
    )

    assert [message["role"] for message in messages] == ["user", "assistant", "user"]
    assert messages[0]["content"] == [_CALL_STARTED]


# ---- the OpenAI side, through the real SDK


class _EndlessBody(httpx.AsyncByteStream):
    """A streamed reply that says one word and then never ends."""

    def __init__(self) -> None:
        self.closed = False

    async def __aiter__(self):
        yield (
            b"event: response.output_text.delta\n"
            b'data: {"type":"response.output_text.delta","delta":"Hi ","item_id":"x",'
            b'"output_index":0,"content_index":0,"sequence_number":1,"logprobs":[]}\n\n'
        )
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize(("level", "effort"), [(None, "none"), ("max", "max")])
async def test_cutting_off_an_openai_reply_closes_its_connection_there_and_then(
    level: Thinking | None, effort: str
) -> None:
    body = _EndlessBody()

    def answer(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["reasoning"] == {"effort": effort}
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body)

    adapter = OpenAIAdapterClass()
    adapter._client = AsyncOpenAI(
        api_key="test", http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer))
    )
    model = model_for(adapter, "6 Luna", [])
    speaking = asyncio.Event()

    async def reply() -> None:
        events = model.round(
            [{"role": "user", "content": "hi"}], instructions="", think=False, level=level
        )
        async with contextlib.aclosing(events):
            async for _ in events:
                speaking.set()
                await asyncio.sleep(60)  # busy saying the first words when the user cuts in

    replying = asyncio.create_task(reply())
    async with asyncio.timeout(2):
        await speaking.wait()
    assert not body.closed
    replying.cancel()
    await asyncio.gather(replying, return_exceptions=True)

    # Not left for the garbage collector: until it closes, the model is still writing.
    assert body.closed


# ---- a whole conversation on an Anthropic model


# How a call's opening line reaches an Anthropic model.
_CALL_STARTED = {
    "type": "text",
    "text": "<note>The user has called you. From here on the conversation is spoken.</note>",
}


async def test_a_search_runs_between_two_model_calls_on_an_anthropic_model() -> None:
    llm = _Claude(
        [_call_starts(), _final(("toolu_1", "who won the race"))],
        [_text("Norris won."), _final()],
    )
    conversation, stt, _ = _conversation(llm)

    stt.say("who won the race?")
    outputs = await _read_until(conversation, "assistant.done")
    await conversation.close()

    assert outputs[-1].text == "Norris won."
    first, second = llm.requests
    # The line that opens a call's history is a note, on the user's side with their words.
    assert first["messages"] == [
        {"role": "user", "content": [_CALL_STARTED, {"type": "text", "text": "who won the race?"}]}
    ]
    _, assistant, result = second["messages"]
    assert assistant == {
        "role": "assistant",
        "content": [
            {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "web_search",
                "input": {"query": "who won the race"},
            },
        ],
    }
    assert result["role"] == "user"
    (block,) = result["content"]
    assert block["type"] == "tool_result"
    assert block["tool_use_id"] == "toolu_1"
    assert "Norris won in Las Vegas." in block["content"]
    assert second["system"] == first["system"]
    assert second["tools"] == first["tools"]


async def test_interrupting_an_anthropic_model_closes_its_stream_and_keeps_what_was_heard() -> None:
    never = asyncio.Event()
    llm = _Claude([_text("Once upon a time"), never, _final()], [_text("Sure."), _final()])
    conversation, stt, clock = _conversation(llm)

    stt.say("tell me a story")
    await _read_until(conversation, "assistant.word")
    await asyncio.sleep(0.01)
    clock.advance(_DELAY + 2.5)  # each word takes a second: two of the four were heard
    stt.say("stop")
    await _read_until(conversation, "assistant.done")
    await conversation.close()

    assert llm.streams[0].closed
    assert llm.requests[1]["messages"] == [
        {"role": "user", "content": [_CALL_STARTED, {"type": "text", "text": "tell me a story"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "Once upon…"}]},
        {"role": "user", "content": [{"type": "text", "text": "stop"}]},
    ]


# ---- what a round was charged for


async def _one_round(model: Model) -> list[object]:
    return [
        event
        async for event in model.round(
            [{"role": "user", "content": "hello"}], instructions="Be brief.\n", think=False
        )
    ]


async def test_an_anthropic_round_ends_with_what_the_provider_says_it_used() -> None:
    final = _final()
    final.usage = SimpleNamespace(
        input_tokens=12,
        cache_read_input_tokens=3000,
        cache_creation_input_tokens=40,
        output_tokens=7,
    )
    llm = _Claude([_text("Hi."), final])
    model = model_for(cast("AnthropicAdapterClass", llm), "Haiku 5.5", [])

    events = await _one_round(model)

    # The provider's input count already leaves out what a cache held.
    assert events[-1] == RoundDone([], Usage(input=12, cache_read=3000, cache_write=40, output=7))


async def test_an_openai_round_ends_with_what_the_provider_says_it_used() -> None:
    used = SimpleNamespace(
        input_tokens=3400,
        input_tokens_details=SimpleNamespace(cached_tokens=3100, cache_write_tokens=0),
        output_tokens=85,
        output_tokens_details=SimpleNamespace(reasoning_tokens=20),
    )
    model = model_for(cast("OpenAIAdapterClass", _OpenAI(usage=used)), "6 Luna", [])

    events = await _one_round(model)

    # The provider's input count includes what a cache held: here it is taken out.
    assert events[-1] == RoundDone(
        [], Usage(input=300, cache_read=3100, cache_write=0, output=85, thinking=20)
    )


@pytest.mark.parametrize(
    "used",
    [
        SimpleNamespace(total_tokens=3),
        SimpleNamespace(input_tokens=None, output_tokens=4),
        SimpleNamespace(input_tokens=12, output_tokens="4"),
    ],
)
async def test_a_reply_is_not_failed_for_a_usage_that_cannot_be_read(used: object) -> None:
    # As an answer by way of a proxy may have it. The count is only written down.
    final = _final()
    final.usage = used
    claude = model_for(
        cast("AnthropicAdapterClass", _Claude([_text("Hi."), final])), "Haiku 5.5", []
    )
    openai = model_for(cast("OpenAIAdapterClass", _OpenAI(usage=used)), "6 Luna", [])

    assert (await _one_round(claude))[-1] == RoundDone([], None)
    assert (await _one_round(openai))[-1] == RoundDone([], None)


async def test_a_round_whose_provider_reports_no_use_ends_with_none() -> None:
    llm = _Claude([_text("Hi."), _final()])
    model = model_for(cast("AnthropicAdapterClass", llm), "Haiku 5.5", [])

    assert (await _one_round(model))[-1] == RoundDone([], None)
