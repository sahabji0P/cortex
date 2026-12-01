"""
Tools a conversation's model may call, one small object each.

A `Tool` holds everything a conversation needs to know of one tool: what the model is
told of it (its `ToolSpec`), how to run a call of it, and how such a call is shown to the
client.

A `Toolbox` holds the tools one conversation can use. Which those are is decided when
the conversation opens, and the list is not changed after that: it is part of the start
of every request, and a prompt cache only helps while that start stays the same.

A connection's tools can be deferred: the model is not told of them up front, and finds
and loads them with `tool_search` (see `model.py`). A tool it loads stays loaded, since
the search's result stays in the history.
"""

import asyncio
import contextlib
import json
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Literal, cast

from app.adapters.openai_adp import OpenAIAdapterClass, OpenAIVia, WebAnswer
from app.adapters.parallel_adp import ParallelAdapterClass, SearchResult
from app.entities.model import SEARCH_TOOL, Item, ModelName, ToolSpec, Usage, found, openai_usage

__all__ = [
    "GEM_TOOL_NAMES",
    "SearchTry",
    "Tool",
    "Toolbox",
    "gem_toolbox",
    "search_tools",
    "tool_search_tool",
    "web_search_tool",
]

# The tools a gem can be given, by name. A gem's config is checked against this when it
# is saved. Each is offered on a call only when it can run there.
GEM_TOOL_NAMES: tuple[str, ...] = ("web_search",)


def _not_shown(arguments: str) -> str | None:
    return None


type _Service = Literal["openai", "parallel"]
type _Outcome = Literal["done", "failed", "cancelled"]


@dataclass(frozen=True, slots=True)
class SearchTry:
    """One try at a web search, as it ended (see `web_search_tool`)."""

    # 1, 2, … within its call. A try after the first ran because the one before failed.
    attempt: int
    # Who ran it: OpenAI's own built-in search, or Parallel's.
    service: _Service
    # The model that ran OpenAI's search; None for Parallel's.
    model: ModelName | None
    # `cancelled`: the call was stopped while this try ran.
    outcome: _Outcome
    error: str | None  # why it failed, in words
    seconds: float
    # How many pages it gave the gem; None unless it is done.
    sources: int | None
    # What it was charged for, None unless it is done: a try that failed or was stopped
    # may have been charged or not. The tokens of OpenAI's request (None for
    # Parallel's), and how many searches it was charged (None if that is not known).
    usage: Usage | None = None
    calls: int | None = None
    # The way OpenAI's request went, the API key or the proxy; None for Parallel's.
    via: OpenAIVia | None = None
    # The mode Parallel's search ran in, which sets its price; None for OpenAI's.
    mode: str | None = None


# Is told each try a web search makes, as that try ends.
type Tried = Callable[[SearchTry], None]


def _not_told(tried: SearchTry) -> None:
    pass


@dataclass(frozen=True, slots=True)
class Tool:
    """One tool: what the model is told of it, and what a call of it does."""

    spec: ToolSpec
    # Runs one call: its arguments as a JSON string in, the result for the model out.
    # It may raise. The failure then goes back to the model as text.
    run: Callable[[str], Awaitable[str]]
    # The text of the `tool.call` event a call sends the client, from its arguments, or
    # None to send no event. It is worked out just before the call runs, and may raise
    # the same way.
    shown: Callable[[str], str | None] = _not_shown
    # The name of the connection it is of, if it is one of a connection's tools.
    connection: str | None = None
    # Runs one call as `run` does, and tells the callable it is given each try it makes
    # at a search service, as that try ends. Only web search has it.
    run_tried: Callable[[str, Tried], Awaitable[str]] | None = None
    # Runs one call as `run` does, given the call's id after its arguments: for a tool
    # whose result names its own call, as `send_worker` does in its boss's log.
    run_called: Callable[[str, str], Awaitable[str]] | None = None

    @property
    def name(self) -> str:
        return self.spec.name


class Toolbox:
    """The tools one conversation can use, in the order the model is told of them."""

    def __init__(self, tools: Sequence[Tool] = ()) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"two tools are called {tool.name!r}")
            self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        """The tool called `name`, or None if there is no such tool here."""
        return self._tools.get(name)

    @property
    def specs(self) -> list[ToolSpec]:
        """What the model is told of each tool, always in the same order."""
        return [tool.spec for tool in self._tools.values()]

    @property
    def tools(self) -> list[Tool]:
        """Every tool, in the order the model is told of them."""
        return list(self._tools.values())

    async def run(
        self,
        name: str,
        arguments: str,
        *,
        show: Callable[[str], None],
        tried: Tried | None = None,
        call_id: str | None = None,
    ) -> str:
        """Run one call. A failure goes back to the model as text, so it can say so.

        `show` is given the text of the call's `tool.call` event, if it has one, just
        before the call runs. Arguments that cannot be read send no event. `tried` is
        told each try a web search makes, if anything is to be. `call_id` is the call's
        id, for a tool that needs it.
        """
        return (await self.attempt(name, arguments, show=show, tried=tried, call_id=call_id))[0]

    async def attempt(
        self,
        name: str,
        arguments: str,
        *,
        show: Callable[[str], None],
        tried: Tried | None = None,
        call_id: str | None = None,
    ) -> tuple[str, bool]:
        """Run one call, as `run` does. Return its result for the model, and whether it failed.

        A call of a tool that is not here failed too. The result's text does not say
        which it was in any one way, so whoever needs to know is told beside it.
        """
        tool = self._tools.get(name)
        if tool is None:
            return f"Unknown tool: {name}", True
        try:
            if (shown := tool.shown(arguments)) is not None:
                show(shown)
            if tool.run_tried is not None and tried is not None:
                return await tool.run_tried(arguments, tried), False
            if tool.run_called is not None and call_id is not None:
                return await tool.run_called(arguments, call_id), False
            return await tool.run(arguments), False
        except Exception as exc:
            return f"{name} failed: {exc}", True


def gem_toolbox(
    names: Sequence[str],
    search: ParallelAdapterClass,
    cancel: Tool,
    history: Sequence[Item],
    connected: Sequence[Tool] = (),
    native: OpenAIAdapterClass | None = None,
) -> Toolbox:
    """The tools a gem is offered, the same in a call and in writing.

    `names` are the tools the gem's config names, `cancel` is `cancel_tool_call` for
    the gem's calls that outlive their replies, `history` is the conversation the tools
    are offered in, and `connected` are the tools of the connections the gem may use
    (see `connection_ent.py`), followed by its tools to watch with (see
    `watch_ent.py`) and its tools for its workers (see `worker_ent.py`). `native` is
    the OpenAI adapter when the gem's model is OpenAI's, whose own search `web_search`
    then runs first (see `web_search_tool`). Web search is offered when the config names
    it and it can run: Parallel's key is set, or `native` is.
    `cancel_tool_call` is offered with any other tool. `tool_search` is offered when
    any connected tool is deferred. A name with no tool behind it here is passed over,
    so a config saved before a tool went still works.

    The order is always the same: web search, `cancel_tool_call`, `tool_search`, the
    connections' tools, the tools to watch with, the tools for workers, then the tools
    that are only declared (below).
    """
    search_tool = web_search_tool(search, native)
    searches = "web_search" in names and (
        search.configured or (native is not None and native.configured)
    )
    called = _called(history)
    tools: list[Tool] = []
    # The conversation may hold calls of a tool the gem is no longer offered: one it
    # could search with, or a connection that has gone or been closed to it. A provider
    # refuses a history with calls of a tool it is not told of, so such a tool stays
    # declared, and a call of it now is answered with why not.
    if searches:
        tools.append(search_tool)
    elif search_tool.name in called:
        tools.append(Tool(search_tool.spec, _not_available))
    if searches or connected:
        tools.append(cancel)
    elif cancel.name in called:
        tools.append(Tool(cancel.spec, _not_available))
    deferred = [tool for tool in connected if tool.spec.deferred]
    # Kept once it has been searched with, even with nothing behind it now: a provider
    # needs it declared to read the searches in the history.
    if deferred or SEARCH_TOOL in called:
        tools.append(tool_search_tool(deferred))
    tools.extend(connected)
    offered = {tool.name for tool in tools}
    tools.extend(
        Tool(_gone(name), _not_available)
        for name in called
        if name not in offered and _TOOL_NAME.fullmatch(name)
    )
    # Likewise a tool a search loaded and that is not offered now: a search's result
    # that names a tool it is not told of is refused. It stays deferred, as it was.
    offered = {tool.name for tool in tools}
    tools.extend(
        Tool(replace(_gone(name), deferred=True), _not_available)
        for name in _loaded(history)
        if name not in offered and _TOOL_NAME.fullmatch(name)
    )
    return Toolbox(tools)


# What either provider takes as a tool's name. A call of anything else in the history
# was never of a tool, and cannot be declared.
_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _called(history: Sequence[Item]) -> list[str]:
    """The names of the tools called in a history, each once, in the order first called."""
    names: dict[str, None] = {}
    for item in history:
        if "type" in item and item["type"] == "function_call":
            names.setdefault(item["name"])
    return list(names)


def _loaded(history: Sequence[Item]) -> list[str]:
    """The names of the tools the searches in a history loaded, each once."""
    searches: set[str] = set()
    names: dict[str, None] = {}
    for item in history:
        if "type" not in item:
            continue
        if item["type"] == "function_call" and item["name"] == SEARCH_TOOL:
            searches.add(item["call_id"])
        elif item["type"] == "function_call_output" and item["call_id"] in searches:
            names.update(dict.fromkeys(found(item["output"]) or []))
    return list(names)


def _gone(name: str) -> ToolSpec:
    """What the model is told of a tool it called once and is not offered now."""
    return ToolSpec(
        name=name,
        description="This tool is not available to you now.",
        parameters={"type": "object", "properties": {}},
        strict=False,
    )


async def _not_available(arguments: str) -> str:
    return "This tool is not available to you now."


_log = logging.getLogger(__name__)

# The model that runs OpenAI's own search, whatever the gem's model is: the fastest.
_NATIVE_MODEL: Literal["6 Luna"] = "6 Luna"
# The mode Parallel's search runs in: the fastest, as the user is waiting in silence.
_PARALLEL_MODE = "turbo"
# What the model that runs OpenAI's own search is told, then today's date, so that it
# looks for what is current. It writes for the gem, not for the user: the gem says it in
# its own words.
_NATIVE_INSTRUCTIONS = (
    "Search the web for what is asked, and report what you found: the facts that answer "
    "it, with names, numbers and dates exactly as the sources give them. Be brief. Write "
    "plain text, with no markdown and no links."
)


def _native_instructions(today: date) -> str:
    return f"{_NATIVE_INSTRUCTIONS} Today is {today.day} {today:%B %Y} (UTC)."


def web_search_tool(search: ParallelAdapterClass, native: OpenAIAdapterClass | None = None) -> Tool:
    """Searching the web. The client is shown the query.

    With `native` (the OpenAI adapter, for a gem whose model is OpenAI's), a search is
    OpenAI's own built-in search first, run by its fastest model, and Parallel's if that
    fails. Otherwise it is Parallel's. The model is told the same tool either way, and
    its result never names the service. Each try is told, as it ends, to whoever runs
    the call with `run_tried` (see `SearchTry`).
    """

    async def run(arguments: str, tried: Tried) -> str:
        query = _query(arguments)
        attempt = 0

        def told(
            service: _Service,
            began: float,
            outcome: _Outcome,
            *,
            error: str | None = None,
            sources: int | None = None,
            usage: Usage | None = None,
            calls: int | None = None,
            via: OpenAIVia | None = None,
        ) -> None:
            # Never into the search: telling of it is no part of what it does.
            with contextlib.suppress(Exception):
                tried(
                    SearchTry(
                        attempt=attempt,
                        service=service,
                        model=_NATIVE_MODEL if service == "openai" else None,
                        outcome=outcome,
                        error=error,
                        seconds=round(time.monotonic() - began, 3),
                        sources=sources,
                        usage=usage,
                        calls=calls,
                        via=via,
                        mode=_PARALLEL_MODE if service == "parallel" else None,
                    )
                )

        if native is not None and native.configured:
            attempt += 1
            began = time.monotonic()
            via: OpenAIVia | None = None
            try:
                # Read as the request starts, which takes the way in use then: the user
                # may switch it while the search runs.
                via = native.via
                answer = await native.search_web(
                    model=_NATIVE_MODEL,
                    query=query,
                    instructions=_native_instructions(datetime.now(UTC).date()),
                    reasoning={"effort": "none"},
                )
            except asyncio.CancelledError:
                told("openai", began, "cancelled", via=via)
                raise
            except Exception as exc:
                told("openai", began, "failed", error=_why(exc), via=via)
                if not search.configured:
                    raise
                _log.warning("OpenAI's web search failed, so Parallel's is used", exc_info=True)
            else:
                told(
                    "openai",
                    began,
                    "done",
                    sources=len(answer.sources),
                    usage=openai_usage(answer),
                    calls=answer.searches,
                    via=via,
                )
                return _format_answer(answer)
        attempt += 1
        began = time.monotonic()
        try:
            found = await search.search(objective=query, queries=[query], mode=_PARALLEL_MODE)
        except asyncio.CancelledError:
            told("parallel", began, "cancelled")
            raise
        except Exception as exc:
            told("parallel", began, "failed", error=_why(exc))
            raise
        told(
            "parallel",
            began,
            "done",
            sources=len(found.results),
            calls=_parallel_searches(found),
        )
        return _format_search(found)

    async def untold(arguments: str) -> str:
        return await run(arguments, _not_told)

    return Tool(_WEB_SEARCH, untold, shown=_query, run_tried=run)


def _parallel_searches(result: SearchResult) -> int:
    """How many searches Parallel charged for: its `sku_search` count, or 1 if it says none.

    A count is only written down: one of another shape never fails the search.
    """
    searches = 0
    with contextlib.suppress(Exception):
        searches = sum(used.count for used in result.usage or [] if used.name == "sku_search")
    return searches or 1


def _why(error: BaseException) -> str:
    """Why a try failed, in words: a timeout reads as one."""
    if isinstance(error, TimeoutError) and not str(error):
        return "timed out"
    return str(error) or type(error).__name__


def _query(arguments: str) -> str:
    return str(json.loads(arguments)["query"])


_WEB_SEARCH = ToolSpec(
    name="web_search",
    description=(
        "Search the web for current or factual information. Never call this for something "
        "a search is already running for: that result arrives by itself."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to look up, as a full question."}
        },
        "required": ["query"],
        "additionalProperties": False,
    },
)


def _format_answer(answer: WebAnswer) -> str:
    """An answer from OpenAI's own search as plain text for the model: it, then its sources.

    The text marks what each page says with the page's number, as "[1]"; the sources are
    listed under the same numbers.
    """
    if not answer.sources:
        return answer.text
    sources = "\n".join(
        f"[{number}] {source.title or source.url} ({source.url})"
        for number, source in enumerate(answer.sources, 1)
    )
    return f"{answer.text}\n\nSources:\n{sources}"


def _format_search(result: SearchResult) -> str:
    """Render search results as plain text for the model."""
    if not result.results:
        return "No results."
    pages = [
        "\n".join(
            [
                f"{page.title or page.url} ({page.url})",
                *([f"Published: {page.publish_date}"] if page.publish_date else []),
                *page.excerpts,
            ]
        )
        for page in result.results
    ]
    return "\n\n".join(pages)


# The most tools one search loads.
_FOUND_MAX = 8
# How many times a word of the query found in a tool's name counts.
_NAME_WEIGHT = 3


def tool_search_tool(deferred: Sequence[Tool]) -> Tool:
    """Finding and loading the `deferred` tools. The client is shown that a tool is looked for.

    Its description says what is behind it, by connection: on some providers a deferred
    tool is not shown to the model at all until it is loaded. It is part of the start of
    every request, so it is made the same way every time.
    """
    counts: dict[str, int] = {}
    for tool in deferred:
        if tool.connection is not None:
            counts[tool.connection] = counts.get(tool.connection, 0) + 1
    behind = "; ".join(f"{name} ({count})" for name, count in counts.items()) or "none now"
    spec = ToolSpec(
        name=SEARCH_TOOL,
        description=(
            "Find and load more tools. Some of your tools are not listed until you search "
            f"for them. Tools behind this search, by connection: {behind}. Search with a "
            "few words of what you need to do. A tool found is yours to call for the rest "
            "of the conversation: do not search for it again."
        ),
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "What the tool should do."}},
            "required": ["query"],
            "additionalProperties": False,
        },
    )

    async def run(arguments: str) -> str:
        return json.dumps({"tools": search_tools(_query(arguments), deferred)})

    return Tool(spec, run, shown=lambda arguments: "Looking for a tool")


def search_tools(query: str, tools: Sequence[Tool]) -> list[str]:
    """The names of the tools that best fit `query`, best first, at most `_FOUND_MAX`.

    A tool is scored by the words of the query found among the words of its name
    (without its connection's key), its description and its arguments' names (a word
    found as the start of one counts: "issue" finds "issues"). A word counts by how rare
    it is among `tools`: one most of them have ("get", "list", "a") counts little, one
    few have counts much. A word found in the tool's name counts `_NAME_WEIGHT` times. A
    query that is a tool's name finds that tool first. Ties keep the tools' own order,
    and a tool that has none of the words is not found.
    """
    asked = set(_words(query))
    documents: list[tuple[list[str], list[str]]] = []
    for tool in tools:
        properties = tool.spec.parameters.get("properties")
        named = cast("dict[object, object]", properties) if isinstance(properties, dict) else {}
        arguments = " ".join(str(name) for name in named)
        # A connection's tool is named `{key}__{tool}`. The key is left out: it is in
        # every name of the connection, so a query that names the connection would find
        # all its tools, and load the eight first ones whatever was asked for.
        name = _words(tool.name.split("__", 1)[-1])
        documents.append((name, [*name, *_words(f"{tool.spec.description} {arguments}")]))
    # How rare each word is, as BM25 weighs it: a word every tool has still counts a little.
    weight = {
        word: math.log(1 + (len(tools) - having + 0.5) / (having + 0.5))
        for word in asked
        for having in [sum(1 for _, own in documents if _has(own, word))]
    }
    scored: list[tuple[float, int, str]] = []
    for index, (tool, (name, own)) in enumerate(zip(tools, documents, strict=True)):
        if tool.name == query.strip():
            scored.append((-math.inf, index, tool.name))
            continue
        score = sum(
            weight[word] * (_NAME_WEIGHT if _has(name, word) else 1)
            for word in asked
            if _has(own, word)
        )
        if score:
            scored.append((-score, index, tool.name))
    return [tool_name for _, _, tool_name in sorted(scored)[:_FOUND_MAX]]


def _has(words: list[str], word: str) -> bool:
    """Whether `word` is one of `words`, or the start of one."""
    return any(one.startswith(word) for one in words)


def _words(text: str) -> list[str]:
    return [word for word in re.split(r"[^a-z0-9]+", text.lower()) if word]
