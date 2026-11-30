import json
from types import SimpleNamespace
from typing import cast

import httpx
import pytest
from openai import AsyncOpenAI, AuthenticationError, Omit
from pydantic import BaseModel

from app.adapters.openai_adp import (
    AnnotationURLCitation,
    OpenAIAdapterClass,
    WebAnswer,
    WebSource,
)


class _LookupArgs(BaseModel):
    city: str


class _Answer(BaseModel):
    city: str
    result: str


class _FunctionCall:
    type = "function_call"
    name = "lookup"
    call_id = "call_123"
    arguments = '{"city":"Bengaluru"}'
    parsed_arguments = _LookupArgs(city="Bengaluru")

    @staticmethod
    def to_dict() -> dict[str, object]:
        return {
            "type": "function_call",
            "name": "lookup",
            "call_id": "call_123",
            "arguments": '{"city":"Bengaluru"}',
            "parsed_arguments": {"city": "Bengaluru"},
        }


class _FakeResponses:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self._responses = [
            SimpleNamespace(
                output=[_FunctionCall()],
                output_parsed=None,
                status="completed",
            ),
            SimpleNamespace(
                output=[],
                output_parsed=_Answer(city="Bengaluru", result="sunny"),
                status="completed",
            ),
        ]

    async def parse(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        return self._responses.pop(0)


class _FakeClient:
    def __init__(self) -> None:
        self.responses = _FakeResponses()


@pytest.mark.asyncio
async def test_structured_response_runs_pydantic_tool_then_parses_final_model() -> None:
    adapter = OpenAIAdapterClass()
    fake_client = _FakeClient()
    adapter._client = cast("AsyncOpenAI", fake_client)
    received: list[_LookupArgs] = []

    async def lookup(arguments: _LookupArgs) -> dict[str, str]:
        received.append(arguments)
        return {"city": arguments.city, "result": "sunny"}

    tool = adapter.Tools.pydantic_function(_LookupArgs, name="lookup")
    response = await adapter.structured_response(
        model="Luna",
        input="Look up Bengaluru",
        output_model=_Answer,
        tools=[tool],
        tool_handlers={"lookup": lookup},
        initial_tool_choice={"type": "function", "name": "lookup"},
    )

    assert response.output_parsed == _Answer(city="Bengaluru", result="sunny")
    assert received == [_LookupArgs(city="Bengaluru")]
    assert len(fake_client.responses.calls) == 2

    first_request, second_request = fake_client.responses.calls
    assert first_request["text_format"] is _Answer
    assert first_request["store"] is False
    assert first_request["include"] == ["reasoning.encrypted_content"]
    assert first_request["tool_choice"] == {"type": "function", "name": "lookup"}
    assert isinstance(second_request["tool_choice"], Omit)

    second_input = cast("list[dict[str, object]]", second_request["input"])
    assert second_input[-2]["type"] == "function_call"
    assert "parsed_arguments" not in second_input[-2]
    assert second_input[-1]["type"] == "function_call_output"
    assert second_input[-1]["call_id"] == "call_123"
    assert json.loads(cast("str", second_input[-1]["output"])) == {
        "city": "Bengaluru",
        "result": "sunny",
    }


@pytest.mark.asyncio
async def test_structured_response_requires_a_handler_for_custom_tools() -> None:
    adapter = OpenAIAdapterClass()
    adapter._client = cast("AsyncOpenAI", _FakeClient())

    with pytest.raises(KeyError, match="No tool handler registered for 'lookup'"):
        await adapter.structured_response(
            model="Luna",
            input="Look up Bengaluru",
            output_model=_Answer,
            tools=[adapter.Tools.pydantic_function(_LookupArgs, name="lookup")],
        )


@pytest.mark.asyncio
async def test_each_way_set_up_gets_a_client_and_the_api_key_is_used_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = "app.adapters.openai_adp.settings"
    monkeypatch.setattr(f"{settings}.openai_api_key", "sk-openai")
    monkeypatch.setattr(f"{settings}.openai_proxy_url", "http://127.0.0.1:8317/v1")
    monkeypatch.setattr(f"{settings}.openai_proxy_key", "proxy-key")

    adapter = OpenAIAdapterClass()
    await adapter.initialize()
    assert (adapter.via, adapter.client.api_key) == ("api", "sk-openai")
    assert str(adapter.client.base_url) == "https://api.openai.com/v1/"

    adapter.use("proxy")
    assert (adapter.via, adapter.client.api_key) == ("proxy", "proxy-key")
    assert str(adapter.client.base_url) == "http://127.0.0.1:8317/v1/"
    await adapter.close()

    # Only the proxy: it is the way without being chosen.
    monkeypatch.setattr(f"{settings}.openai_api_key", "")
    adapter = OpenAIAdapterClass()
    await adapter.initialize()
    assert (adapter.via, adapter.configured) == ("proxy", True)
    await adapter.close()
    monkeypatch.setattr(f"{settings}.openai_api_key", "sk-openai")

    # Only the key: no proxy to switch to.
    monkeypatch.setattr(f"{settings}.openai_proxy_url", "")
    adapter = OpenAIAdapterClass()
    await adapter.initialize()
    assert adapter.via == "api"
    assert not adapter.is_set_up("proxy")
    with pytest.raises(ValueError, match="not set up"):
        adapter.use("proxy")
    await adapter.close()

    # Nothing set up.
    monkeypatch.setattr(f"{settings}.openai_api_key", "")
    adapter = OpenAIAdapterClass()
    await adapter.initialize()
    assert (adapter.via, adapter.configured) == ("api", False)


class _SearchResponses:
    """`responses` of a client that answers one request with the output given."""

    def __init__(self, *output: object, status: str = "completed", usage: object = None) -> None:
        self.calls: list[dict[str, object]] = []
        self._response = SimpleNamespace(output=list(output), status=status, usage=usage)

    async def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        return self._response


class _SearchClient:
    def __init__(self, responses: _SearchResponses) -> None:
        self.responses = responses
        self.options: dict[str, object] = {}

    def with_options(self, **options: object) -> "_SearchClient":
        self.options = options
        return self


def _cited(text: str, mark: str, url: str, title: str) -> AnnotationURLCitation:
    start = text.index(mark)
    return AnnotationURLCitation(
        type="url_citation", start_index=start, end_index=start + len(mark), url=url, title=title
    )


async def test_a_web_search_marks_its_inline_links_by_number_with_clean_sources() -> None:
    tagged = "https://example.com/race?utm_source=openai"
    race = f"([example.com]({tagged}))"
    other = "([x.org](https://x.org/grid?utm_source=openai&lang=en))"
    text = f"Norris won the race {race}. Piastri was second {other}, as before {race}."
    # Given out of order: the numbers follow the text.
    marks = [
        _cited(text, other, "https://x.org/grid?utm_source=openai&lang=en", "Grid"),
        _cited(text, race, tagged, "Race report"),
    ]
    last = text.rindex(race)
    marks.append(
        AnnotationURLCitation(
            type="url_citation",
            start_index=last,
            end_index=last + len(race),
            url=tagged,
            title="Race report",
        )
    )
    responses = _SearchResponses(
        _searched("search"),
        SimpleNamespace(
            type="message",
            content=[SimpleNamespace(type="output_text", text=text, annotations=marks)],
        ),
    )
    client = _SearchClient(responses)
    adapter = OpenAIAdapterClass()
    adapter._client = cast("AsyncOpenAI", client)

    answer = await adapter.search_web(
        model="6 Luna", query="who won", instructions="Report.", reasoning={"effort": "none"}
    )

    assert answer == WebAnswer(
        "Norris won the race [1]. Piastri was second [2], as before [1].",
        [
            WebSource("Race report", "https://example.com/race"),
            WebSource("Grid", "https://x.org/grid?lang=en"),
        ],
        searches=1,
    )
    [request] = responses.calls
    assert request["tools"] == [{"type": "web_search"}]
    assert request["tool_choice"] == "required"
    assert request["store"] is False
    assert client.options == {"timeout": 20.0, "max_retries": 0}


def _searched(action: str) -> SimpleNamespace:
    return SimpleNamespace(
        type="web_search_call", action=SimpleNamespace(type=action, queries=["a", "b"])
    )


async def test_a_web_search_says_its_tokens_and_how_many_searches_it_made() -> None:
    usage = SimpleNamespace(input_tokens=8600, output_tokens=120)
    responses = _SearchResponses(
        # One search with two queries is one search; opening a page is none.
        _searched("search"),
        _searched("open_page"),
        _searched("search"),
        SimpleNamespace(type="web_search_call"),
        SimpleNamespace(
            type="message",
            content=[SimpleNamespace(type="output_text", text="Sunny.", annotations=[])],
        ),
        usage=usage,
    )
    adapter = OpenAIAdapterClass()
    adapter._client = cast("AsyncOpenAI", _SearchClient(responses))

    answer = await adapter.search_web(model="6 Luna", query="weather", instructions="Report.")

    assert (answer.usage, answer.searches) == (usage, 2)


async def test_a_span_that_is_not_the_link_is_left_in_the_text() -> None:
    text = "Sunny, 21 degrees."
    responses = _SearchResponses(
        SimpleNamespace(
            type="message",
            content=[
                SimpleNamespace(
                    type="output_text",
                    text=text,
                    annotations=[_cited(text, "21 degrees", "https://w.example", "Weather")],
                )
            ],
        )
    )
    adapter = OpenAIAdapterClass()
    adapter._client = cast("AsyncOpenAI", _SearchClient(responses))

    answer = await adapter.search_web(model="6 Luna", query="weather", instructions="Report.")

    assert answer == WebAnswer(text, [WebSource("Weather", "https://w.example")])


@pytest.mark.parametrize("status", ["incomplete", "failed"])
async def test_a_web_search_that_does_not_finish_raises(status: str) -> None:
    adapter = OpenAIAdapterClass()
    adapter._client = cast("AsyncOpenAI", _SearchClient(_SearchResponses(status=status)))

    with pytest.raises(RuntimeError, match="stopped before finishing"):
        await adapter.search_web(model="6 Luna", query="x", instructions="Report.")


async def test_a_web_search_with_no_text_raises() -> None:
    adapter = OpenAIAdapterClass()
    adapter._client = cast("AsyncOpenAI", _SearchClient(_SearchResponses()))

    with pytest.raises(RuntimeError, match="gave no answer"):
        await adapter.search_web(model="6 Luna", query="x", instructions="Report.")


class _Refusing(_SearchResponses):
    async def create(self, **kwargs: object) -> object:
        request = httpx.Request("POST", "https://api.example/v1/responses")
        raise AuthenticationError(
            "Error code: 401 - Incorrect API key provided: sk-proj-****abc.",
            response=httpx.Response(401, request=request),
            body={
                "message": "Incorrect API key provided: sk-proj-****abc.",
                "code": "invalid_api_key",
            },
        )


async def test_a_refused_web_search_says_its_status_and_code_and_never_the_key() -> None:
    adapter = OpenAIAdapterClass()
    adapter._client = cast("AsyncOpenAI", _SearchClient(_Refusing()))

    with pytest.raises(RuntimeError) as refused:
        await adapter.search_web(model="6 Luna", query="x", instructions="Report.")

    assert str(refused.value) == "OpenAI refused the search (401, invalid_api_key)"
