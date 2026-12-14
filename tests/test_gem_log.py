"""The gem's log: its order, what a gem remembers in it, and what else it holds."""

import asyncio
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from bson import ObjectId

from app.entities.cold_start import Cache
from app.entities.compaction import Compacted, closing
from app.entities.conversation_ent import ConversationEntityClass, Stored
from app.entities.conversation_store import (
    REMEMBERED,
    ConversationStoreClass,
    LogEntry,
    remembered,
)
from app.entities.gem_ent import GemEntityClass
from app.entities.gem_log import Cause, LogEntityClass, Recording
from app.entities.history import Added, line, said, stubs
from app.entities.instructions import Layer
from app.entities.loop import ToolCall
from app.entities.model import ModelCall, ToolSpec, Usage
from app.entities.prices import PRICED
from app.entities.tools import SearchTry, Tool
from tests.test_chat import _docdb, _stored_items

_NOW = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)


def _user(text: str) -> Added:
    return Added({"role": "user", "content": text}, _NOW)


async def _conversations() -> tuple[Any, ConversationStoreClass, ConversationEntityClass]:
    docdb, adapter = _docdb()
    store = ConversationStoreClass(adapter)
    return docdb, store, ConversationEntityClass(gems=GemEntityClass(adapter), store=store)


async def test_items_are_numbered_in_the_order_they_are_added() -> None:
    docdb, _, conversations = await _conversations()
    gem_id = ObjectId()

    stored = await conversations.add(gem_id, Stored([]), [_user("one"), _user("two")], "chat")
    await conversations.add(gem_id, stored, [_user("three")], "chat")

    assert [(d["seq"], d["kind"]) for d in _stored_items(docdb)] == [
        (0, "user.said"),
        (1, "user.said"),
        (2, "user.said"),
    ]


async def test_each_gem_has_its_own_numbers() -> None:
    docdb, _, conversations = await _conversations()
    one, other = ObjectId(), ObjectId()

    await conversations.add(one, Stored([]), [_user("hello")], "chat")
    await conversations.add(other, Stored([]), [_user("hello")], "chat")

    assert [d["seq"] for d in _stored_items(docdb)] == [0, 0]


async def test_the_numbers_carry_on_after_a_restart() -> None:
    docdb, store, conversations = await _conversations()
    gem_id = ObjectId()
    stored = await conversations.add(gem_id, Stored([]), [_user("one"), _user("two")], "chat")

    # New entities over the same database, as after a restart.
    again = ConversationEntityClass(gems=conversations._gems, store=store)
    await again.add(gem_id, stored, [_user("three")], "chat")

    assert [d["seq"] for d in _stored_items(docdb)] == [0, 1, 2]


async def test_two_who_open_a_gems_log_at_once_do_not_hand_out_a_number_twice() -> None:
    _, store, conversations = await _conversations()
    gem_id = ObjectId()
    await conversations.add(gem_id, Stored([]), [_user("one")], "chat")
    log = LogEntityClass(store)

    await log.open(gem_id)
    first = log.take(gem_id)
    # A second reading of where the log stands does not undo what was counted since.
    await log.open(gem_id)

    assert list(first) == [1]
    assert list(log.take(gem_id, 2)) == [2, 3]


async def test_what_is_remembered_is_stored_as_the_kind_it_is_with_who_wrote_it() -> None:
    docdb, _, conversations = await _conversations()
    late = ToolCall("late_1", "web_search", '{"deferred_result_for": "c1"}', output="Sunny.")

    await conversations.add(
        ObjectId(),
        Stored([]),
        [
            line("The user has called you.", "call-line"),
            _user("hello"),
            Added({"role": "assistant", "content": "Hi."}, _NOW, source="gem"),
            *stubs([late]),
        ],
        "call",
    )

    assert [(d["kind"], d["data"]["source"]) for d in _stored_items(docdb)] == [
        ("note.written", "call-line"),
        ("user.said", "user"),
        ("gem.said", "gem"),
        ("tool.called", "background-result"),
        ("tool.result", "background-result"),
    ]
    # A stub and its result say which call's result they carry, beside the item.
    assert [d["data"].get("delivers") for d in _stored_items(docdb)] == [
        None,
        None,
        None,
        "c1",
        "c1",
    ]
    # Every entry has one shape: the item is in what is known of it, as the model is
    # sent it, and a field with nothing to say is left out.
    said = _stored_items(docdb)[1]
    assert set(said) == {"_id", "gem_id", "kind", "seq", "at", "turn", "data"}
    assert said["data"] == {
        "item": {"role": "user", "content": "hello"},
        "mode": "call",
        "source": "user",
    }


# ---- what happened, beside what is remembered


def _log(docdb: Any) -> list[dict[str, Any]]:
    """Everything stored of every gem's log, in the order of its numbers."""
    return sorted(docdb.collections.get("GemLog", []), key=lambda d: d["seq"])


def _kinds(docdb: Any) -> list[str]:
    return [d["kind"] for d in _log(docdb)]


def _of(docdb: Any, kind: str) -> list[dict[str, Any]]:
    return [d["data"] for d in _log(docdb) if d["kind"] == kind]


def _tool(name: str = "web_search", connection: str | None = None, **spec: Any) -> Tool:
    async def run(arguments: str) -> str:
        return "done"

    told = ToolSpec(name, spec.pop("description", "Search the web."), {"type": "object"}, **spec)
    return Tool(told, run, connection=connection)


def _described(recording: Recording, *, model: str = "6 Luna", via: str = "api", **parts: Any):
    recording.describe(
        model=cast("Any", model),
        via=lambda: via,
        layers=parts.get("layers", [Layer("darbar", "Hello.\n\n"), Layer("gem", "You are X.\n")]),
        tools=parts.get("tools", [_tool()]),
        thinking=parts.get("thinking"),
    )
    return recording


async def _recording(
    mode: str = "chat",
) -> tuple[Any, ConversationEntityClass, ObjectId, Recording]:
    docdb, _, conversations = await _conversations()
    gem_id = ObjectId()
    await conversations.load(gem_id)
    return docdb, conversations, gem_id, conversations.recording(gem_id, cast("Any", mode))


async def test_what_happens_and_what_is_remembered_share_one_order() -> None:
    docdb, conversations, gem_id, recording = await _recording()

    # As a conversation does it: each thing is handed over the moment it is final.
    turn = recording.turn("user")
    recording.remember(_user("hello"))
    request = turn.sent([{"role": "user", "content": "hello"}], False)
    request.first()
    request.done("Hi.", [], Usage(input=10, cache_read=0, cache_write=0, output=2))
    recording.remember(Added({"role": "assistant", "content": "Hi."}, _NOW, source="gem"))
    turn.closed(finished=True, kept=None)
    await conversations.stored(gem_id)

    assert _kinds(docdb) == [
        "turn.opened",
        "user.said",
        "request.sent",
        "request.done",
        "gem.said",
        "turn.closed",
    ]
    assert [d["seq"] for d in _log(docdb)] == list(range(6))
    # Only the entries of the kinds a gem remembers are its conversation.
    assert [entry.kind for entry in await conversations._store.load(gem_id)] == [
        "user.said",
        "gem.said",
    ]


async def test_a_request_is_written_down_with_its_tokens_and_what_they_cost() -> None:
    docdb, conversations, _, recording = await _recording()
    turn = _described(recording).turn("user")

    recording.remember(_user("hello"))
    request = turn.sent([{"role": "user", "content": "hello"}], True)
    request.first()
    request.done(
        "Hi.",
        [ModelCall("c1", "web_search", '{"query": "x"}')],
        Usage(input=300, cache_read=3100, cache_write=0, output=85, thinking=20),
    )
    await conversations.log.written()

    sent, done = (d for d in _log(docdb) if d["kind"].startswith("request."))
    # A request holds none of what it was sent: only how many items that was.
    assert sent["data"] == {"request": 1, "attempt": 1, "think": True, "count": 1}
    assert sent["turn"] == done["turn"] == 1
    data = done["data"]
    assert data["first_token_at"] is not None
    assert {key: value for key, value in data.items() if key != "first_token_at"} == {
        "request": 1,
        "attempt": 1,
        "outcome": "done",
        "text": "Hi.",
        "reasoning": None,
        "calls": [{"call_id": "c1", "name": "web_search", "arguments": '{"query": "x"}'}],
        "usage": {"input": 300, "cache_read": 3100, "cache_write": 0, "output": 85, "thinking": 20},
        "cost_usd": 0.0001035,
        "priced": "2026-12-13",
        "error": None,
    }


async def test_a_request_writes_down_its_reasoning_but_does_not_count_it_as_sent() -> None:
    docdb, conversations, _, recording = await _recording()
    turn = _described(recording).turn("user")
    # Reasoning is replayed within a reply, but never remembered, so a request cannot be
    # rebuilt from the log with it.
    thinking = {"type": "reasoning", "model": "6 Luna", "text": "Checked.", "block": {}}
    items = [{"role": "user", "content": "hello"}, thinking]

    recording.remember(_user("hello"))
    turn.sent(items, False).done("Hi.", [], None, "Checked.")
    turn.sent(items, False).done("Hi.", [], None)
    await conversations.log.written()

    assert [entry["count"] for entry in _of(docdb, "request.sent")] == [1, 1]
    assert [entry["reasoning"] for entry in _of(docdb, "request.done")] == ["Checked.", None]


async def test_a_request_cut_while_the_model_produced_has_no_usage_and_no_cost() -> None:
    docdb, conversations, _, recording = await _recording()
    turn = _described(recording).turn("user")

    recording.remember(_user("hello"))
    turn.sent([{"role": "user", "content": "hello"}], False).stopped(
        "Once upon", asyncio.CancelledError()
    )
    turn.sent([{"role": "user", "content": "hello"}], False).stopped(
        "", RuntimeError("the model call failed")
    )
    await conversations.log.written()

    cut, failed = _of(docdb, "request.done")
    assert (cut["outcome"], cut["text"], cut["usage"], cut["cost_usd"], cut["error"]) == (
        "cut",
        "Once upon",
        None,
        None,
        None,
    )
    assert (failed["outcome"], failed["error"]) == ("failed", "the model call failed")


async def _searched(*tries: SearchTry) -> list[dict[str, Any]]:
    """The `search.ran` entries written for these tries of one search, in order."""
    docdb, conversations, _, recording = await _recording()
    turn = _described(recording).turn("user")
    for tried in tries:
        turn.tried(ToolCall("c1", "web_search", '{"query": "x"}'), tried)
    await conversations.log.written()
    return _of(docdb, "search.ran")


def _openai_try(outcome: str = "done", **fields: Any) -> SearchTry:
    done = outcome == "done"
    return SearchTry(
        **{
            "attempt": 1,
            "service": "openai",
            "model": "6 Luna",
            "outcome": cast("Any", outcome),
            "error": None,
            "seconds": 4.2,
            "sources": 3 if done else None,
            "usage": Usage(input=3000, cache_read=5600, cache_write=0, output=200, thinking=0)
            if done
            else None,
            "calls": 1 if done else None,
            "via": "proxy",
            **fields,
        }
    )


def _parallel_try(outcome: str = "done", **fields: Any) -> SearchTry:
    done = outcome == "done"
    return SearchTry(
        **{
            "attempt": 2,
            "service": "parallel",
            "model": None,
            "outcome": cast("Any", outcome),
            "error": None,
            "seconds": 0.9,
            "sources": 5 if done else None,
            "calls": 1 if done else None,
            "mode": "turbo",
            **fields,
        }
    )


async def test_openais_own_search_is_written_with_its_tokens_searches_and_cost() -> None:
    (tried,) = await _searched(_openai_try())

    assert {key: tried[key] for key in ("usage", "calls", "via", "cost_usd", "priced")} == {
        "usage": {
            "input": 3000,
            "cache_read": 5600,
            "cache_write": 0,
            "output": 200,
            "thinking": 0,
        },
        "calls": 1,
        # Through the proxy, costed as with the API key.
        "via": "proxy",
        # 3,000 at $0.10, 5,600 at $0.01 and 200 at $0.50 for a million: $0.000456; and
        # one search at $10 for a thousand.
        "cost_usd": 0.010456,
        "priced": PRICED,
    }


async def test_parallels_search_is_written_with_its_searches_and_cost() -> None:
    (tried,) = await _searched(_parallel_try())

    assert {key: tried[key] for key in ("usage", "calls", "via", "cost_usd", "priced")} == {
        "usage": None,
        "calls": 1,
        "via": None,
        # One search in its fastest mode, at $1 for a thousand.
        "cost_usd": 0.001,
        "priced": PRICED,
    }


async def test_a_try_that_failed_or_was_stopped_has_no_cost_not_a_cost_of_nothing() -> None:
    tries = await _searched(
        _openai_try("failed", error="down"),
        _parallel_try("cancelled"),
        # Even were something counted of one that did not end well.
        _openai_try("failed", calls=1, usage=Usage(10, 0, 0, 0)),
    )

    assert [(t["outcome"], t["cost_usd"], t["priced"]) for t in tries] == [
        ("failed", None, None),
        ("cancelled", None, None),
        ("failed", None, None),
    ]
    # The way OpenAI's request went is known whatever became of it.
    assert [t["via"] for t in tries] == ["proxy", None, "proxy"]


async def test_a_long_search_is_costed_at_the_higher_prices() -> None:
    long = Usage(input=272_001, cache_read=0, cache_write=0, output=0)

    (tried,) = await _searched(_openai_try(usage=long))

    # 272,001 at $0.20 for a million, and one search at $10 for a thousand.
    assert tried["cost_usd"] == 0.0644002


async def test_a_search_whose_count_or_tokens_are_not_known_has_no_cost() -> None:
    tries = await _searched(_openai_try(calls=None), _openai_try(usage=None))

    assert [(t["cost_usd"], t["priced"]) for t in tries] == [(None, None), (None, None)]


async def test_a_request_was_sent_what_the_gem_remembered_before_it() -> None:
    docdb, conversations, gem_id, recording = await _recording()
    one: list[Any] = [{"role": "user", "content": "one"}]
    three = [*one, {"role": "assistant", "content": "Hi."}, {"role": "user", "content": "two"}]

    turn = recording.turn("user")
    recording.remember(_user("one"))
    turn.sent(one, False)
    recording.remember(Added({"role": "assistant", "content": "Hi."}, _NOW, source="gem"))
    recording.remember(_user("two"))
    turn.sent(three, False)
    # The same again, as when a reply was cut before it left anything.
    turn.sent(three, False)
    await conversations.stored(gem_id)

    sent = [d for d in _log(docdb) if d["kind"] == "request.sent"]
    assert [d["data"]["count"] for d in sent] == [1, 3, 3]
    # Nothing of it is written a second time: what a request was sent is every
    # remembered entry before it, in order.
    for request, items in zip(sent, (one, three, three), strict=True):
        before = [d for d in _log(docdb) if d["kind"] in REMEMBERED and d["seq"] < request["seq"]]
        assert [d["data"]["item"] for d in before] == items
    assert all(set(d["data"]) == {"request", "attempt", "think", "count"} for d in sent)


async def test_a_change_of_model_instructions_or_tools_is_written_before_the_request() -> None:
    docdb, conversations, _, recording = await _recording()
    items: list[Any] = [{"role": "user", "content": "hello"}]
    recording.remember(_user("hello"))

    _described(recording).turn("user").sent(items, False)
    # The same again: nothing changed, so nothing is written but the request.
    _described(recording).turn("user").sent(items, False)
    _described(recording, model="Haiku 5.5").turn("user").sent(items, False)
    changed = [Layer("darbar", "Hello.\n\n"), Layer("gem", "You are Y.\n")]
    _described(recording, model="Haiku 5.5", layers=changed).turn("user").sent(items, False)
    await conversations.log.written()

    assert [k for k in _kinds(docdb) if k not in ("turn.opened", "user.said")] == [
        "settings.changed",
        "request.sent",
        "request.sent",
        "settings.changed",
        "request.sent",
        "settings.changed",
        "request.sent",
    ]
    whole, model, instructions = _of(docdb, "settings.changed")
    assert set(whole) == {"model", "instructions", "tools"}
    assert whole["model"] == {"name": "6 Luna", "provider": "OpenAI", "via": "api"}
    assert whole["tools"] == [
        {
            "name": "web_search",
            "description": "Search the web.",
            "parameters": '{\n  "type": "object"\n}',
            "connection": None,
            "deferred": False,
        }
    ]
    # Only the part that changed, in full.
    assert model == {"model": {"name": "Haiku 5.5", "provider": "Anthropic", "via": "api"}}
    assert instructions == {
        "instructions": [
            {"name": "darbar", "text": "Hello.\n\n"},
            {"name": "gem", "text": "You are Y.\n"},
        ]
    }


async def test_a_change_of_thinking_level_is_written_before_the_request() -> None:
    docdb, conversations, _, recording = await _recording()
    items: list[Any] = [{"role": "user", "content": "hello"}]
    recording.remember(_user("hello"))

    _described(recording, thinking="high").turn("user").sent(items, False)
    # The same again: nothing changed, so nothing is written but the request.
    _described(recording, thinking="high").turn("user").sent(items, False)
    # Back to none: written as null, the model's own least.
    _described(recording, thinking=None).turn("user").sent(items, False)
    await conversations.log.written()

    entries = _of(docdb, "settings.changed")
    # The first writes everything, thinking among it; the last only the level, cleared.
    assert entries[0]["thinking"] == "high"
    assert entries[1] == {"thinking": None}


async def test_the_way_to_a_provider_is_read_again_for_every_request() -> None:
    docdb, conversations, _, recording = await _recording()
    via = ["api"]
    recording.describe(model="6 Luna", via=lambda: via[0], layers=[], tools=[])
    turn = recording.turn("user")

    turn.sent([], False)
    via[0] = "proxy"
    turn.sent([], False)
    await conversations.log.written()

    changes = _of(docdb, "settings.changed")
    assert changes[1] == {"model": {"name": "6 Luna", "provider": "OpenAI", "via": "proxy"}}


async def test_after_a_restart_nothing_is_said_to_have_changed_and_the_numbers_carry_on() -> None:
    docdb, conversations, gem_id, recording = await _recording()
    recording.remember(_user("one"))
    _described(recording).turn("user").sent([{"role": "user", "content": "one"}], False)
    await conversations.log.written()

    again = ConversationEntityClass(gems=conversations._gems, store=conversations._store)
    await again.load(gem_id)
    turn = _described(again.recording(gem_id, "chat")).turn("user")
    turn.sent([{"role": "user", "content": "one"}], False)
    await again.log.written()

    assert _kinds(docdb).count("settings.changed") == 1
    assert [d["turn"] for d in _log(docdb) if d["kind"] == "turn.opened"] == [1, 2]
    requests = _of(docdb, "request.sent")
    assert [d["request"] for d in requests] == [1, 2]


async def test_a_tool_call_is_written_down_when_it_starts_and_when_it_ends() -> None:
    docdb, conversations, _, recording = await _recording()
    turn = recording.turn("user")
    turn.sent([], False)
    release = asyncio.Event()

    async def run() -> str:
        await release.wait()
        return "Sunny."

    slow = ToolCall("c1", "web_search", '{"query": "x"}', tool=_tool(connection="tracker"))
    slow.running = asyncio.create_task(run())
    stopped = ToolCall("c2", "web_search", "{}")
    stopped.running = asyncio.create_task(run())
    turn.tool(slow)
    turn.tool(stopped)
    # Its reply was cut while it ran: it carries on in the background.
    slow.mark = "placeholder"
    turn.backgrounded(slow)
    stopped.running.cancel()
    release.set()
    await asyncio.gather(slow.running, stopped.running, return_exceptions=True)
    await asyncio.sleep(0)
    await conversations.log.written()

    started = _of(docdb, "tool.started")
    # Its arguments are not written again: they are in the request that made the call.
    assert started[0] == {
        "request": 1,
        "call_id": "c1",
        "name": "web_search",
        "connection": "tracker",
    }
    assert _of(docdb, "tool.backgrounded") == [{"call_id": "c1"}]
    done = {data["call_id"]: data for data in _of(docdb, "tool.done")}
    seconds = {call_id: data.pop("seconds") for call_id, data in done.items()}
    assert all(isinstance(took, float) and took >= 0 for took in seconds.values())
    # It ended in the background, where nothing remembers its result yet: it is here.
    assert done["c1"] == {
        "call_id": "c1",
        "outcome": "done",
        "background": True,
        "result": "Sunny.",
    }
    assert done["c2"] == {"call_id": "c2", "outcome": "cancelled", "background": False}
    # Each entry of a call names the turn that made it.
    assert {d["turn"] for d in _log(docdb) if d["kind"].startswith("tool.")} == {1}


async def test_a_tool_that_failed_within_its_reply_ends_as_failed() -> None:
    docdb, conversations, _, recording = await _recording()
    turn = recording.turn("user")

    async def run() -> str:
        return "web_search failed: no network"

    call = ToolCall("c1", "web_search", "{}")
    call.running = asyncio.create_task(run())
    turn.tool(call)
    # The loop notes on the call that its tool failed, beside the text.
    call.failed = True
    await call.running
    await asyncio.sleep(0)
    await conversations.log.written()

    (done,) = _of(docdb, "tool.done")
    # It ended within its reply: what the model was told is in the entry that remembers
    # the result, and is not written here a second time.
    assert {key: value for key, value in done.items() if key != "seconds"} == {
        "call_id": "c1",
        "outcome": "failed",
        "background": False,
    }


async def test_a_request_whose_cost_cannot_be_worked_out_is_still_written_down() -> None:
    docdb, conversations, _, recording = await _recording()
    turn = _described(recording).turn("user")

    # A count that is no number: the cost is unknown, and the request's end is kept.
    odd = Usage(input=cast("Any", "many"), cache_read=0, cache_write=0, output=3)
    turn.sent([], False).done("Hi.", [], odd)
    await conversations.log.written()

    (done,) = _of(docdb, "request.done")
    assert (done["outcome"], done["text"], done["cost_usd"]) == ("done", "Hi.", None)


async def test_a_time_is_shown_the_same_when_it_is_told_and_when_it_is_read_back() -> None:
    _, conversations, gem_id, recording = await _recording()
    heard: list[dict[str, Any]] = []

    async def listener(gem: str, entry: dict[str, Any]) -> None:
        heard.append(entry)

    conversations.log.listen(listener)
    recording.turn("user")
    await conversations.add(gem_id, Stored([]), [_user("hello")], "chat")
    await asyncio.sleep(0)

    read = [line.shown() for line in await conversations._store.page(gem_id, before=None, limit=9)]
    assert [entry["at"] for entry in heard] == [entry["at"] for entry in read]
    # To the millisecond, in UTC.
    assert all(len(entry["at"]) == len("2026-11-19T12:00:00.000Z") for entry in read)


async def test_a_turn_closes_as_finished_cut_or_failed() -> None:
    docdb, conversations, _, recording = await _recording("call")

    recording.turn("user").closed(finished=True, kept=None)
    recording.turn("gem").closed(finished=False, kept="Once upon…")
    # Cut before any of it got through: nothing is kept, and it was still cut.
    recording.turn("user").closed(finished=False, kept=None)
    failed = recording.turn("background_result")
    failed.failed(RuntimeError("the model call failed"))
    failed.closed(finished=False, kept=None)
    failed.closed(finished=True, kept=None)  # said once
    await conversations.log.written()

    opened = _of(docdb, "turn.opened")
    assert [d["by"] for d in opened] == ["user", "gem", "user", "background_result"]
    assert {d["mode"] for d in opened} == {"call"}
    assert _of(docdb, "turn.closed") == [
        {"outcome": "finished", "error": None},
        # What was kept of a cut reply is in the entries that remember it, not here.
        {"outcome": "cut", "error": None},
        {"outcome": "cut", "error": None},
        {"outcome": "failed", "error": "the model call failed"},
    ]


async def test_whoever_listens_is_told_each_entry_as_it_is_written_down() -> None:
    _, conversations, gem_id, recording = await _recording("call")
    heard: list[tuple[str, dict[str, Any]]] = []

    async def listener(gem: str, entry: dict[str, Any]) -> None:
        heard.append((gem, entry))

    conversations.log.listen(listener)
    recording.call_opened()
    recording.remember(line("The user has called you.", "call-line"))
    recording.remember(_user("hello"))
    conversations.log.ignore(listener)
    recording.call_closed()
    await asyncio.sleep(0)

    # Each is told the moment it is numbered, in order, whatever kind it is.
    assert [gem for gem, _ in heard] == [str(gem_id)] * 3
    opened, note, said = (entry for _, entry in heard)
    assert [entry["seq"] for _, entry in heard] == [0, 1, 2]
    assert (opened["kind"], opened["turn"]) == ("call.opened", None)
    assert opened["at"].endswith("Z")
    assert (note["kind"], note["source"], note["mode"]) == ("note.written", "call-line", "call")
    assert note["item"] == {"role": "developer", "content": "The user has called you."}
    assert (said["kind"], said["source"], said["mode"]) == ("user.said", "user", "call")
    assert said["item"] == {"role": "user", "content": "hello"}


async def test_a_log_that_cannot_be_written_fails_nothing() -> None:
    docdb, conversations, gem_id, recording = await _recording()
    docdb.breaks_after = 0

    turn = recording.turn("user")
    turn.sent([], False)
    await conversations.log.written()
    docdb.breaks_after = None
    await conversations.add(gem_id, Stored([]), [_user("hello")], "chat")

    # What happened was lost, and nothing failed for it. What is remembered is stored,
    # after it in the order.
    assert [(d["kind"], d["seq"]) for d in _log(docdb)] == [("user.said", 2)]


async def test_what_is_remembered_and_could_not_be_stored_is_tried_again_in_order() -> None:
    docdb, conversations, gem_id, recording = await _recording()
    docdb.breaks_after = 0

    recording.remember(_user("one"))
    await conversations.log.written()
    # Whoever waits for it to be stored is told it is not.
    with pytest.raises(ConnectionError):
        await conversations.log.stored(gem_id)
    assert _log(docdb) == []

    # The database is back. What is added now is not stored ahead of what was held.
    docdb.breaks_after = None
    recording.remember(_user("two"))
    await conversations.log.stored(gem_id)

    assert [(d["seq"], d["data"]["item"]["content"]) for d in _log(docdb)] == [
        (0, "one"),
        (1, "two"),
    ]


async def test_what_was_given_up_is_never_stored_later() -> None:
    docdb, conversations, gem_id, recording = await _recording()
    docdb.breaks_after = 0

    recording.remember(_user("one"))
    # Whoever holds the conversation fails for it, and does not try again.
    with pytest.raises(ConnectionError):
        await conversations.stored(gem_id)
    docdb.breaks_after = None
    recording.remember(_user("two"))
    await conversations.stored(gem_id)

    # What comes next started from what was stored, so "one" must not turn up after it.
    assert [d["data"]["item"]["content"] for d in _log(docdb)] == ["two"]


async def test_what_is_given_up_while_its_write_is_on_its_way_is_not_stored_when_that_fails() -> (
    None
):
    docdb, conversations, gem_id, recording = await _recording()
    docdb.slow = asyncio.Event()
    docdb.breaks_after = 0

    recording.remember(_user("given up"))
    waiting = asyncio.create_task(conversations.stored(gem_id))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    # Whoever waited is stopped while the write is on its way, as when the user hangs
    # up while a call is opening. Only then does the write fail.
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    docdb.slow.set()
    await conversations.log.written(gem_id)
    docdb.slow, docdb.breaks_after = None, None

    # What comes next starts from what is stored, so what was given up stays out.
    assert (await conversations.load(gem_id)).items == []
    recording.remember(_user("next"))
    await conversations.stored(gem_id)
    assert [d["data"]["item"]["content"] for d in _log(docdb)] == ["next"]


async def test_a_writer_that_is_stopped_mid_write_loses_nothing_that_is_remembered() -> None:
    docdb, conversations, gem_id, recording = await _recording()
    docdb.slow = asyncio.Event()

    recording.remember(_user("held"))
    await asyncio.sleep(0)
    writer = conversations.log._gems[gem_id].writing
    assert writer is not None
    writer.cancel()
    await asyncio.gather(writer, return_exceptions=True)
    docdb.slow = None

    # Nobody was told it is stored: whoever waits next has it written.
    await conversations.stored(gem_id)
    assert [d["data"]["item"]["content"] for d in _log(docdb)] == ["held"]


async def test_a_change_that_could_not_be_written_down_is_said_again_in_full() -> None:
    docdb, conversations, gem_id, recording = await _recording()

    # The change written when the conversation is described is lost.
    docdb.breaks_after = 0
    _described(recording)
    await conversations.log.written(gem_id)
    docdb.breaks_after = None
    recording.request(None, [], False)
    await conversations.log.written(gem_id)

    (changed,) = (d for d in _log(docdb) if d["kind"] == "settings.changed")
    assert set(changed["data"]) == {"model", "instructions", "tools"}
    # Said again just before the request, which is the next thing written.
    assert [d["kind"] for d in _log(docdb)] == ["settings.changed", "request.sent"]


async def test_a_turn_whose_opening_was_lost_does_not_give_its_number_away_after_a_restart() -> (
    None
):
    docdb, conversations, gem_id, recording = await _recording()

    # The turn's opening and its request are lost. What the user said in it is stored.
    docdb.breaks_after = 0
    turn = recording.turn("user")
    request = turn.sent([], False)
    await conversations.log.written(gem_id)
    docdb.breaks_after = None
    recording.remember(said("hello", turn=turn.number))
    request.done("Hi.", [], None)
    await conversations.stored(gem_id)

    again = ConversationEntityClass(gems=conversations._gems, store=conversations._store)
    await again.load(gem_id)
    later = again.recording(gem_id, "chat").turn("user")
    assert (turn.number, later.number) == (1, 2)
    assert later.sent([{"role": "user", "content": "hello"}], False).number == 2


async def test_a_write_that_stops_part_way_leaves_no_call_without_its_result() -> None:
    docdb, conversations, gem_id, recording = await _recording()
    call = ToolCall("c1", "web_search", "{}", output="Sunny.")
    # The write stops after its first entry.
    docdb.breaks_after = 1

    for added in stubs([call], "gem"):
        recording.remember(added)
    with pytest.raises(ConnectionError):
        await conversations.log.stored(gem_id)

    # What it did put in was taken out again.
    assert _log(docdb) == []
    docdb.breaks_after = None
    await conversations.log.stored(gem_id)
    assert _kinds(docdb) == ["tool.called", "tool.result"]


async def test_deleting_a_gem_keeps_its_log_and_what_was_running_is_written_to_its_end() -> None:
    docdb, _, conversations = await _conversations()
    gems = conversations._gems
    gem = await gems.create(name="Gem One")
    await conversations.load(gem.id)
    recording = conversations.recording(gem.id, "chat")
    turn = recording.turn("user")
    recording.remember(_user("hello"))
    await conversations.log.written()

    await gems.delete(str(gem.id))
    # A reply under way when its gem is deleted ends as it would have: what it costs
    # and how it ended are in the log, which is kept.
    request = turn.sent([{"role": "user", "content": "hello"}], False)
    request.done("Hi.", [], None)
    turn.closed(finished=True, kept=None)
    await conversations.stored(gem.id)
    await conversations.log.written()

    assert await conversations.gone(gem.id)
    assert _kinds(docdb) == [
        "turn.opened",
        "user.said",
        "request.sent",
        "request.done",
        "turn.closed",
    ]
    shown = await conversations.messages(str(gem.id))
    assert [message.text for message in shown] == ["hello"]


async def test_a_conversation_made_with_no_log_writes_nothing_down() -> None:
    recording = Recording()

    turn = recording.turn("user")
    recording.remember(_user("hello"))
    request = turn.sent([{"role": "user", "content": "hello"}], False)
    request.done("Hi.", [], None)
    turn.closed(finished=True, kept=None)

    assert (turn.number, request.number) == (None, None)


async def test_the_log_is_read_back_in_pages_newest_first() -> None:
    _, conversations, gem_id, recording = await _recording()
    for _ in range(3):
        recording.turn("user").closed(finished=True, kept=None)
    await conversations.log.written()
    store = conversations._store

    latest = await store.page(gem_id, before=None, limit=4)
    earlier = await store.page(gem_id, before=latest[0].seq, limit=4)

    assert [line.seq for line in latest] == [2, 3, 4, 5]
    assert [line.seq for line in earlier] == [0, 1]
    shown = latest[-1].shown()
    assert shown == {
        "seq": 5,
        "at": shown["at"],
        "kind": "turn.closed",
        "turn": 3,
        "outcome": "finished",
        "error": None,
    }
    one = await store.one(gem_id, 4)
    assert one is not None and one.shown()["by"] == "user"
    assert await store.one(gem_id, 99) is None


# ---- a cold start


async def test_describing_says_whether_anything_changed_since_the_last_request() -> None:
    docdb, conversations, _, recording = await _recording()
    layers = [Layer("gem", "You are X.\n")]
    terse = [Layer("gem", "You are terse.\n")]

    # Nothing was sent yet, so nothing could be cached: written down, but no change.
    assert not recording.describe(model="6 Luna", via=lambda: "api", layers=layers, tools=[])
    recording.request(1, [], False)
    assert not recording.describe(model="6 Luna", via=lambda: "api", layers=layers, tools=[])
    # The way to the provider is part of the model.
    assert recording.describe(model="6 Luna", via=lambda: "proxy", layers=layers, tools=[])
    assert recording.provider == "OpenAI"
    # A compaction's own request writes the change down, but caches nothing: the
    # change still holds against the last request that could.
    assert recording.describe(model="6 Luna", via=lambda: "api", layers=terse, tools=[])
    recording.request(None, [closing()], False, compaction=7)
    assert recording.describe(model="6 Luna", via=lambda: "api", layers=terse, tools=[])
    recording.request(2, [], False)
    assert not recording.describe(model="6 Luna", via=lambda: "api", layers=terse, tools=[])
    await conversations.log.written()
    assert [e["kind"] for e in _log(docdb) if e["kind"] == "settings.changed"] == [
        "settings.changed",
        "settings.changed",
        "settings.changed",
    ]


async def test_a_cold_start_is_written_down_in_order_and_must_be_stored() -> None:
    docdb, conversations, gem_id, recording = await _recording()
    docdb.breaks_after = 0

    recording.cold("quiet", 4)
    await conversations.log.written()
    # Like what the gem remembers, whoever waits for it is told it is not stored.
    with pytest.raises(ConnectionError):
        await conversations.log.stored(gem_id)

    docdb.breaks_after = None
    recording.remember(_user("one"))
    await conversations.log.stored(gem_id)

    cold, one = _log(docdb)
    assert (cold["seq"], cold["kind"], cold["data"]) == (
        0,
        "cache.cold",
        {"reason": "quiet", "before": 4},
    )
    assert (one["seq"], one["kind"]) == (1, "user.said")


async def test_a_cold_start_that_was_given_up_is_never_stored_later() -> None:
    docdb, conversations, gem_id, recording = await _recording()
    docdb.breaks_after = 0

    recording.cold("settings", 2)
    with pytest.raises(ConnectionError):
        await conversations.stored(gem_id)
    docdb.breaks_after = None
    recording.remember(_user("two"))
    await conversations.stored(gem_id)

    assert _kinds(docdb) == ["user.said"]


async def test_the_cache_is_read_since_the_last_reset() -> None:
    _, store, conversations = await _conversations()
    gem_id = ObjectId()
    await conversations.log.open(gem_id)
    recording = conversations.recording(gem_id, "chat")

    assert await store.cache(gem_id) == Cache()
    turn = recording.turn("user")
    turn.sent([], False)  # 1
    recording.cold("quiet", 1)  # 2
    turn.sent([], False)  # 3
    await conversations.log.written()

    cache = await store.cache(gem_id)
    assert (cache.sent, cache.cached, cache.before) == (3, 3, 1)
    assert cache.sent_at is not None
    # As it stood before the second request.
    assert (await store.cache(gem_id, before=3)).sent == 1
    # A reset forgets both.
    await conversations.log.record_reset(gem_id)
    assert await store.cache(gem_id) == Cache()


# ---- compaction


async def test_a_request_knows_the_number_of_its_request_sent() -> None:
    docdb, _, conversations = await _conversations()
    gem_id = ObjectId()
    await conversations.log.open(gem_id)

    request = conversations.recording(gem_id, "chat").turn("user").sent([], False)

    await conversations.log.written()
    [sent] = [d for d in _log(docdb) if d["kind"] == "request.sent"]
    assert request.seq == sent["seq"]
    # With no log, nothing is written down, and it has no number.
    assert Recording().turn("user").sent([], False).seq is None


async def test_a_compaction_is_no_turn_and_its_entries_name_it() -> None:
    docdb, _, conversations = await _conversations()
    gem_id = ObjectId()
    await conversations.log.open(gem_id)
    recording = conversations.recording(gem_id, "chat")

    compaction = recording.compaction()  # 0
    request = compaction.sent([closing()])  # 1
    request.done("{}", [], Usage(input=10, cache_read=0, cache_write=0, output=2))  # 2
    compaction.ended(done=True)  # 3
    compaction.ended(done=False)  # written once
    # The next reply's turn is the first: a compaction takes no turn number.
    reply = recording.turn("user")  # 4
    reply.sent([], False).done("Hi.", [], None)  # 5, 6

    await conversations.log.written()
    log = _log(docdb)
    assert compaction.seq == 0
    assert [(d["kind"], d["turn"]) for d in log] == [
        ("compaction.started", None),
        ("request.sent", None),
        ("request.done", None),
        ("compaction.ended", None),
        ("turn.opened", 1),
        ("request.sent", 1),
        ("request.done", 1),
    ]
    # The user asked for it, unless it says who else did.
    assert log[0]["data"] == {"by": "user"}
    assert (log[1]["data"]["compaction"], log[2]["data"]["compaction"]) == (0, 0)
    assert log[3]["data"] == {"compaction": 0, "outcome": "done", "error": None}
    # Every other request is as it was: it names no compaction.
    assert "compaction" not in log[5]["data"]
    assert "compaction" not in log[6]["data"]


@pytest.mark.parametrize(
    ("error", "outcome", "said"),
    [
        (RuntimeError("the model went away"), "failed", "the model went away"),
        (asyncio.CancelledError(), "cut", None),
    ],
)
async def test_a_compaction_that_failed_or_was_stopped_ends_so(
    error: BaseException, outcome: str, said: str | None
) -> None:
    docdb, _, conversations = await _conversations()
    gem_id = ObjectId()
    await conversations.log.open(gem_id)
    compaction = conversations.recording(gem_id, "chat").compaction()

    if isinstance(error, Exception):
        compaction.failed(error)
        compaction.failed(RuntimeError("a later one"))
    compaction.ended(done=False)

    await conversations.log.written()
    [ended] = [d for d in _log(docdb) if d["kind"] == "compaction.ended"]
    assert ended["data"] == {"compaction": compaction.seq, "outcome": outcome, "error": said}


async def test_a_compaction_is_written_at_once_and_read_back_in_force() -> None:
    docdb, store, conversations = await _conversations()
    gem_id = ObjectId()
    log = conversations.log
    await log.open(gem_id)
    compaction = conversations.recording(gem_id, "chat").compaction("boss")  # 0

    first = await log.record_compacted(
        gem_id, compaction.seq or 0, summary="One.", through=7, by="boss"
    )
    second = await log.record_compacted(gem_id, 5, summary="Two.", through=9)

    await log.written()
    assert [d["kind"] for d in _log(docdb)] == [
        "compaction.started",
        "context.compacted",
        "context.compacted",
    ]
    [started, one, two] = _log(docdb)
    assert started["data"] == {"by": "boss"}
    assert (one["seq"], one["turn"], one["data"]) == (
        first,
        None,
        {"summary": "One.", "through": 7, "by": "boss", "compaction": 0},
    )
    assert two["data"]["by"] == "user"
    # The latest is in force, and before it the one before.
    assert await store.compacted(gem_id) == Compacted("Two.", 9)
    assert (await store.cache(gem_id)).compacted == second
    assert (await store.cache(gem_id, before=second)).compacted == first
    assert await store.compacted(gem_id, before=second) == Compacted("One.", 7)
    assert await store.compacted(gem_id, before=first) is None
    # A reset clears it.
    await log.record_reset(gem_id)
    assert await store.compacted(gem_id) is None


async def test_a_compaction_that_cannot_be_stored_raises_and_nothing_is_kept() -> None:
    docdb, store, conversations = await _conversations()
    gem_id = ObjectId()
    await conversations.log.open(gem_id)
    docdb.breaks_on_kind = "context.compacted"

    with pytest.raises(ConnectionError, match="the database went away"):
        await conversations.log.record_compacted(gem_id, 0, summary="One.", through=7)

    assert await store.compacted(gem_id) is None


# ---- events: what came in, and the gem told of it


def _event_told(text: str, came: int) -> Added:
    """An event as the gem is told it: a user message, written by the event, not the user."""
    return Added({"role": "user", "content": text}, _NOW, source="event", delivers=came)


async def test_an_event_told_is_remembered_as_its_own_kind_not_as_the_users_words() -> None:
    docdb, store, conversations = await _conversations()
    gem_id = ObjectId()

    await conversations.add(
        gem_id, Stored([]), [_user("hello"), _event_told("<event>…</event>", 7)], "chat"
    )

    assert [(d["kind"], d["data"]["source"]) for d in _stored_items(docdb)] == [
        ("user.said", "user"),
        ("event.received", "event"),
    ]
    assert "event.received" in REMEMBERED
    # It says which `event.came` it tells by that entry's number, and reads back so.
    told = (await store.load(gem_id))[-1]
    assert told.kind == "event.received"
    assert told.data.delivers == 7
    assert told.data.item == {"role": "user", "content": "<event>…</event>"}


async def test_the_events_waiting_are_those_since_the_reset_that_nothing_has_told() -> None:
    _, store, _ = await _conversations()
    gem_id = ObjectId()

    def came(seq: int, kind: str = "event.came") -> LogEntry:
        return LogEntry(gem_id=gem_id, kind=kind, seq=seq, at=_NOW, data={"name": "x"})

    await store.write([came(0), came(1)])
    await store.write([came(2, "gem.reset")])  # both are forgotten
    await store.write([came(3), came(4), came(5)])
    await store.write([remembered(gem_id, 6, _event_told("four", 4), "chat")])

    assert [entry.seq for entry in await store.pending_events(gem_id)] == [3, 5]


async def test_an_event_that_came_is_written_at_once_and_raises_if_it_is_not_stored() -> None:
    docdb, store, conversations = await _conversations()
    gem_id = ObjectId()
    log = conversations.log
    await log.open(gem_id)
    told: list[dict[str, Any]] = []

    async def listener(gem: str, entry: dict[str, Any]) -> None:
        told.append(entry)

    log.listen(listener)
    entry = await log.record_event(gem_id, {"watch_id": "w1", "name": "push"})

    # Stored by the time it returns, with no turn, and told to whoever listens.
    assert [(d["seq"], d["kind"], d["turn"]) for d in _log(docdb)] == [(0, "event.came", None)]
    assert entry.data == {"watch_id": "w1", "name": "push"}
    await asyncio.sleep(0)
    assert [one["kind"] for one in told] == ["event.came"]

    docdb.breaks_on_kind = "event.came"
    with pytest.raises(ConnectionError):
        await log.record_event(gem_id, {"watch_id": "w1", "name": "push"})
    # Not held to be tried again: it is not something the gem remembers.
    docdb.breaks_on_kind = None
    await conversations.stored(gem_id)
    assert _kinds(docdb) == ["event.came"]
    assert [e.seq for e in await store.pending_events(gem_id)] == [0]


async def test_a_reset_says_which_events_came_before_it() -> None:
    _, _, conversations = await _conversations()
    gem_id = ObjectId()
    log = conversations.log
    await log.open(gem_id)

    before = await log.record_event(gem_id, {})
    reset = await log.record_reset(gem_id)
    after = await log.record_event(gem_id, {})

    assert reset == before.seq + 1
    assert log.reset_since(gem_id, before.seq)
    assert not log.reset_since(gem_id, after.seq)


async def test_a_turn_can_be_opened_by_an_event() -> None:
    docdb, conversations, _, recording = await _recording()

    recording.turn("event")
    await conversations.log.written()

    assert [(d["kind"], d["data"]) for d in _log(docdb)] == [
        ("turn.opened", {"by": "event", "mode": "chat"})
    ]


async def test_a_woken_turn_says_what_opened_it() -> None:
    docdb, conversations, _, recording = await _recording()

    recording.turn("event", Cause(events=(4, 7)))
    recording.turn("background_result", Cause(calls=("call_1",)))
    # Results and events told together: both are named, and `by` is the event.
    recording.turn("event", Cause(events=(9,), calls=("call_2", "call_3")))
    # Nothing to name: no cause, as for a turn the user or the gem opens.
    recording.turn("background_result", Cause())
    recording.turn("user")
    await conversations.log.written()

    assert [d["data"] for d in _log(docdb)] == [
        {"by": "event", "mode": "chat", "cause": {"events": [4, 7]}},
        {"by": "background_result", "mode": "chat", "cause": {"calls": ["call_1"]}},
        {
            "by": "event",
            "mode": "chat",
            "cause": {"events": [9], "calls": ["call_2", "call_3"]},
        },
        {"by": "background_result", "mode": "chat"},
        {"by": "user", "mode": "chat"},
    ]


async def test_a_workers_task_opens_a_turn_numbered_before_and_names_its_bosss_call() -> None:
    docdb, conversations, gem_id, recording = await _recording()

    # The number is taken first, so the boss can write it down before the turn opens.
    assert conversations.log.turn_number(gem_id) == 1
    recording.turn("boss", Cause(gem="b1", call_id="call_9", sent=12), number=1)
    # Once taken, it is not given again.
    recording.turn("boss", Cause(gem="b1", call_id="call_10"))
    await conversations.log.written()

    assert [(d["turn"], d["data"]) for d in _log(docdb)] == [
        (
            1,
            {"by": "boss", "mode": "chat", "cause": {"gem": "b1", "call_id": "call_9", "sent": 12}},
        ),
        (
            2,
            {
                "by": "boss",
                "mode": "chat",
                "cause": {"gem": "b1", "call_id": "call_10", "sent": None},
            },
        ),
    ]
