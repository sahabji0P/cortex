"""The tools a conversation's model may call, without a conversation around them."""

import asyncio
import json
import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import httpx
import openai
import pytest

from app.adapters.openai_adp import WebAnswer, WebSource
from app.entities.model import ToolSpec, Usage
from app.entities.tools import SearchTry, Tool, Toolbox, gem_toolbox, web_search_tool

if TYPE_CHECKING:
    from app.adapters.openai_adp import OpenAIAdapterClass
    from app.adapters.parallel_adp import ParallelAdapterClass


def _spec(name: str) -> ToolSpec:
    return ToolSpec(name=name, description=f"The {name} tool.", parameters={})


def _tool(name: str, *, answer: str = "done", fails: bool = False, shows: bool = False) -> Tool:
    async def run(arguments: str) -> str:
        if fails:
            raise RuntimeError("boom")
        return answer

    def shown(arguments: str) -> str | None:
        return f"running {name} with {arguments}" if shows else None

    return Tool(_spec(name), run, shown=shown)


class _Search:
    """The Parallel adapter: records each search and answers with the pages given, or fails."""

    def __init__(
        self,
        *pages: SimpleNamespace,
        configured: bool = True,
        fails: Exception | None = None,
        usage: list[SimpleNamespace] | None = None,
    ) -> None:
        self.configured = configured
        self.searches: list[dict[str, object]] = []
        self._pages = list(pages)
        self._fails = fails
        self._usage = usage

    async def search(self, **request: object) -> SimpleNamespace:
        self.searches.append(request)
        if self._fails is not None:
            raise self._fails
        return SimpleNamespace(results=self._pages, usage=self._usage)


class _Native:
    """The OpenAI adapter's own web search: records each search, and answers or fails."""

    configured = True

    def __init__(
        self,
        answer: WebAnswer | None = None,
        *,
        fails: Exception | None = None,
        gate: asyncio.Event | None = None,
        via: str = "api",
    ) -> None:
        self.via = via
        self.searches: list[dict[str, object]] = []
        self._answer = answer
        self._fails = fails
        self._gate = gate

    async def search_web(self, **request: object) -> WebAnswer:
        self.searches.append(request)
        if self._gate is not None:
            await self._gate.wait()
        if self._fails is not None:
            raise self._fails
        if self._answer is None:
            raise RuntimeError("the search stopped before finishing (incomplete)")
        return self._answer


def _searching(search: _Search, native: _Native | None = None) -> Toolbox:
    return Toolbox(
        [
            web_search_tool(
                cast("ParallelAdapterClass", search), cast("OpenAIAdapterClass | None", native)
            )
        ]
    )


def _page(**fields: object) -> SimpleNamespace:
    page = {"title": "Race report", "url": "https://example.com/race", "publish_date": None}
    return SimpleNamespace(**{**page, "excerpts": [], **fields})


# ---- the toolbox


def test_the_specs_keep_the_order_the_tools_were_given_in() -> None:
    toolbox = Toolbox([_tool("b"), _tool("a"), _tool("c")])

    assert [spec.name for spec in toolbox.specs] == ["b", "a", "c"]
    assert Toolbox().specs == []


def test_a_tool_is_found_by_name() -> None:
    tool = _tool("a")
    toolbox = Toolbox([tool])

    assert toolbox.get("a") is tool
    assert toolbox.get("b") is None


def test_two_tools_may_not_share_a_name() -> None:
    with pytest.raises(ValueError, match="two tools are called 'a'"):
        Toolbox([_tool("a"), _tool("a")])


async def test_a_call_runs_its_tool_and_returns_the_result() -> None:
    toolbox = Toolbox([_tool("a", answer="the result")])
    shown: list[str] = []

    assert await toolbox.run("a", "{}", show=shown.append) == "the result"
    # This tool sends no event.
    assert shown == []


async def test_a_call_is_shown_before_it_runs() -> None:
    happened: list[str] = []

    async def run(arguments: str) -> str:
        happened.append("ran")
        return ""

    toolbox = Toolbox([Tool(_spec("a"), run, shown=lambda arguments: f"shown {arguments}")])

    await toolbox.run("a", '{"x": 1}', show=happened.append)

    assert happened == ['shown {"x": 1}', "ran"]


async def test_a_failure_goes_back_to_the_model_as_text() -> None:
    toolbox = Toolbox([_tool("a", fails=True, shows=True)])
    shown: list[str] = []

    assert await toolbox.run("a", "{}", show=shown.append) == "a failed: boom"
    assert shown == ["running a with {}"]


async def test_a_tool_that_needs_its_calls_id_is_given_it() -> None:
    async def run(arguments: str) -> str:
        return "no id"

    async def run_called(arguments: str, call_id: str) -> str:
        return f"{call_id} with {arguments}"

    toolbox = Toolbox([Tool(_spec("a"), run, run_called=run_called)])

    assert await toolbox.run("a", "{}", show=print, call_id="call_1") == "call_1 with {}"
    # Run with no id, as a test may, it runs as any other tool.
    assert await toolbox.run("a", "{}", show=print) == "no id"


async def test_a_call_of_a_tool_that_is_not_there_says_so() -> None:
    assert await Toolbox().run("web_search", "{}", show=print) == "Unknown tool: web_search"


# ---- searching the web


async def test_a_search_shows_its_query_and_returns_the_pages_as_text() -> None:
    search = _Search(
        _page(publish_date="2026-11-08", excerpts=["Norris won.", "Piastri was second."]),
        _page(title=None, url="https://example.com/other"),
    )
    shown: list[str] = []

    output = await _searching(search).run(
        "web_search", json.dumps({"query": "who won the race"}), show=shown.append
    )

    assert shown == ["who won the race"]
    # The fastest mode: the user waits in silence while it runs.
    assert search.searches == [
        {"objective": "who won the race", "queries": ["who won the race"], "mode": "turbo"}
    ]
    assert output == (
        "Race report (https://example.com/race)\n"
        "Published: 2026-11-08\n"
        "Norris won.\n"
        "Piastri was second.\n"
        "\n"
        "https://example.com/other (https://example.com/other)"
    )


async def test_a_search_that_finds_nothing_says_so() -> None:
    output = await _searching(_Search()).run("web_search", '{"query": "x"}', show=print)

    assert output == "No results."


async def test_a_search_without_a_query_fails_without_being_shown_or_run() -> None:
    search = _Search()
    shown: list[str] = []

    output = await _searching(search).run("web_search", '{"q": "x"}', show=shown.append)

    assert output == "web_search failed: 'query'"
    assert shown == []
    assert search.searches == []


def test_the_search_spec_is_strict() -> None:
    tool = web_search_tool(cast("ParallelAdapterClass", _Search()))

    assert tool.name == "web_search"
    assert tool.spec.parameters["additionalProperties"] is False


async def test_on_an_openai_model_a_search_is_openais_own_with_its_sources() -> None:
    native = _Native(
        WebAnswer(
            "Norris won the race [1]. Piastri was second [2].",
            [WebSource("Race report", "https://example.com/race"), WebSource("", "https://x.org")],
        )
    )
    search = _Search(_page())
    shown: list[str] = []

    output = await _searching(search, native).run(
        "web_search", json.dumps({"query": "who won the race"}), show=shown.append
    )

    assert shown == ["who won the race"]
    [request] = native.searches
    # Run by the fastest model, with no thinking, whatever the gem's model is.
    assert request["model"] == "6 Luna"
    assert request["query"] == "who won the race"
    assert request["reasoning"] == {"effort": "none"}
    # Told today's date, so that it looks for what is current.
    assert re.search(r"Today is \d{1,2} [A-Z][a-z]+ \d{4} \(UTC\)\.$", str(request["instructions"]))
    assert search.searches == []
    # Nothing in it names the service. The sources keep the numbers the text marks.
    assert output == (
        "Norris won the race [1]. Piastri was second [2].\n"
        "\n"
        "Sources:\n"
        "[1] Race report (https://example.com/race)\n"
        "[2] https://x.org (https://x.org)"
    )


async def test_an_answer_with_no_sources_is_only_its_text() -> None:
    native = _Native(WebAnswer("Sunny, 21 degrees.", []))

    output = await _searching(_Search(), native).run("web_search", '{"query": "x"}', show=print)

    assert output == "Sunny, 21 degrees."


async def test_a_failed_openai_search_falls_back_to_parallel() -> None:
    native = _Native()
    search = _Search(_page(excerpts=["Norris won."]))

    output = await _searching(search, native).run("web_search", '{"query": "x"}', show=print)

    assert len(native.searches) == 1
    assert len(search.searches) == 1
    assert output == "Race report (https://example.com/race)\nNorris won."


async def test_a_failed_openai_search_with_no_parallel_key_fails() -> None:
    search = _Search(configured=False)

    output = await _searching(search, _Native()).run("web_search", '{"query": "x"}', show=print)

    assert output == "web_search failed: the search stopped before finishing (incomplete)"
    assert search.searches == []


# ---- each try of a search, told


async def _tried(search: _Search, native: _Native | None = None) -> tuple[str, list[SearchTry]]:
    """A search for "x", with each try it told: its result for the model, and the tries."""
    tries: list[SearchTry] = []
    output = await _searching(search, native).run(
        "web_search", '{"query": "x"}', show=print, tried=tries.append
    )
    return output, tries


async def _stopped(native: _Native) -> list[SearchTry]:
    """The tries a search for "x" told when it was stopped while its first try ran."""
    tries: list[SearchTry] = []
    running = asyncio.create_task(
        _searching(_Search(_page()), native).run(
            "web_search", '{"query": "x"}', show=print, tried=tries.append
        )
    )
    await asyncio.sleep(0)

    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    return tries


def _try(tried: SearchTry) -> tuple[object, ...]:
    """A try as it is told, but for how long it took."""
    return (
        tried.attempt,
        tried.service,
        tried.model,
        tried.outcome,
        tried.error,
        tried.sources,
    )


async def test_openais_own_search_tells_one_try_with_its_model_and_its_sources() -> None:
    sources = [WebSource("Race report", "https://example.com/race"), WebSource("", "https://x.org")]
    native = _Native(WebAnswer("Norris won [1][2].", sources))

    _, tries = await _tried(_Search(_page()), native)

    assert [_try(tried) for tried in tries] == [(1, "openai", "6 Luna", "done", None, 2)]
    assert tries[0].seconds >= 0


async def test_a_fallback_tells_the_failed_openai_try_and_then_parallels() -> None:
    search = _Search(_page(), _page(url="https://example.com/2"))

    output, tries = await _tried(search, _Native())

    assert [_try(tried) for tried in tries] == [
        (1, "openai", "6 Luna", "failed", "the search stopped before finishing (incomplete)", None),
        (2, "parallel", None, "done", None, 2),
    ]
    # Telling the tries changes nothing of what the model is given.
    assert output == (
        "Race report (https://example.com/race)\n\nRace report (https://example.com/2)"
    )


async def test_on_a_claude_model_a_search_tells_parallels_one_try() -> None:
    _, tries = await _tried(_Search(_page()))

    assert [_try(tried) for tried in tries] == [(1, "parallel", None, "done", None, 1)]


async def test_a_try_that_times_out_says_so() -> None:
    timed_out = openai.APITimeoutError(request=httpx.Request("POST", "https://api.openai.com"))

    _, tries = await _tried(_Search(fails=TimeoutError()), _Native(fails=timed_out))

    assert [(tried.service, tried.outcome, tried.error) for tried in tries] == [
        ("openai", "failed", "Request timed out."),
        ("parallel", "failed", "timed out"),
    ]


async def test_a_failed_openai_try_with_no_parallel_key_is_the_only_try() -> None:
    _, tries = await _tried(_Search(configured=False), _Native())

    assert [(tried.attempt, tried.service, tried.outcome) for tried in tries] == [
        (1, "openai", "failed")
    ]


async def test_a_search_stopped_while_a_try_runs_tells_that_try_cancelled() -> None:
    tries = await _stopped(_Native(gate=asyncio.Event()))

    assert [_try(tried) for tried in tries] == [(1, "openai", "6 Luna", "cancelled", None, None)]


def _charged(tried: SearchTry) -> tuple[object, ...]:
    """What a try says it was charged for, and how its request went."""
    return (tried.usage, tried.calls, tried.via, tried.mode)


async def test_openais_own_search_tells_its_tokens_its_searches_and_its_way_in() -> None:
    used = SimpleNamespace(
        input_tokens=8600,
        output_tokens=120,
        input_tokens_details=SimpleNamespace(cached_tokens=6000),
        output_tokens_details=SimpleNamespace(reasoning_tokens=0),
    )
    native = _Native(WebAnswer("Sunny.", [], used, 2))

    _, tries = await _tried(_Search(_page()), native)

    # What it read of the pages is in its input, a cache's read apart.
    assert [_charged(tried) for tried in tries] == [
        (Usage(input=2600, cache_read=6000, cache_write=0, output=120, thinking=0), 2, "api", None)
    ]


async def test_openais_own_search_through_the_proxy_says_so() -> None:
    native = _Native(WebAnswer("Sunny.", []), via="proxy")

    _, tries = await _tried(_Search(_page()), native)

    # A count that could not be read is not known, not none.
    assert [_charged(tried) for tried in tries] == [(None, None, "proxy", None)]


async def test_parallels_search_tells_the_searches_it_charged_and_its_mode() -> None:
    usage = [SimpleNamespace(name="sku_search", count=2), SimpleNamespace(name="other", count=7)]

    _, tries = await _tried(_Search(_page(), usage=usage))

    assert [_charged(tried) for tried in tries] == [(None, 2, None, "turbo")]


async def test_parallels_search_that_says_no_count_is_one_search() -> None:
    _, tries = await _tried(_Search(_page()))

    assert [_charged(tried) for tried in tries] == [(None, 1, None, "turbo")]


async def test_a_try_that_did_not_end_well_tells_nothing_charged_but_its_way_in() -> None:
    _, tries = await _tried(_Search(fails=TimeoutError()), _Native(via="proxy"))

    assert [_charged(tried) for tried in tries] == [
        (None, None, "proxy", None),
        (None, None, None, "turbo"),
    ]


async def test_a_try_stopped_while_it_runs_tells_its_way_in_only() -> None:
    tries = await _stopped(_Native(gate=asyncio.Event(), via="proxy"))

    assert [(tried.outcome, *_charged(tried)) for tried in tries] == [
        ("cancelled", None, None, "proxy", None)
    ]


async def test_a_search_whose_tries_cannot_be_told_still_answers() -> None:
    def broken(tried: SearchTry) -> None:
        raise RuntimeError("the log is down")

    output = await _searching(_Search(_page()), _Native()).run(
        "web_search", '{"query": "x"}', show=print, tried=broken
    )

    assert output == "Race report (https://example.com/race)"


def _offered(search: _Search, native: _Native | None) -> list[str]:
    cancel = _tool("cancel_tool_call")
    toolbox = gem_toolbox(
        ["web_search"],
        cast("ParallelAdapterClass", search),
        cancel,
        [],
        native=cast("OpenAIAdapterClass | None", native),
    )
    return [spec.name for spec in toolbox.specs]


def test_web_search_is_offered_when_either_search_can_run() -> None:
    assert _offered(_Search(), None) == ["web_search", "cancel_tool_call"]
    # On an OpenAI model it needs no key of Parallel's.
    assert _offered(_Search(configured=False), _Native()) == ["web_search", "cancel_tool_call"]
    # On a Claude model it does.
    assert _offered(_Search(configured=False), None) == []
