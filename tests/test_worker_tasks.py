"""A worker's task, run by chat as a turn of the worker's own conversation, end to end.

A boss and its worker run here on one store, with chat, the event sink and the workers
as the app makes them. The model is test_chat's fake, one for each of the two, routed
by who the instructions say it is: their requests interleave in an order of their own.
"""

import asyncio
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from bson import ObjectId
from openai import AsyncOpenAI

from app.adapters.openai_adp import OpenAIAdapterClass
from app.entities.call_ent import CallEntityClass, CallRefused
from app.entities.chat_ent import ChatEntityClass, ChatEvent
from app.entities.compaction import WORKER_COMPACT_OVER
from app.entities.compaction_ent import CompactionEntityClass
from app.entities.conversation_ent import ConversationEntityClass
from app.entities.conversation_store import ConversationStoreClass
from app.entities.darbar_ent import DarbarEntityClass
from app.entities.events_ent import EventsEntityClass
from app.entities.gem_ent import GemConfig, GemEntityClass
from app.entities.tools import Tool, Toolbox
from app.entities.worker_ent import WorkerEntityClass
from app.entities.written_ent import STOPPED
from app.routers.link.service import LinkServiceV1Class
from tests.test_chat import _LLM, _close, _docdb, _NoKey, _open, _said, _Searches
from tests.test_compactions import _summary
from tests.test_one_conversation import _Model, _spoken, _Voice
from tests.test_voice_conversation import (
    _completed,
    _delta,
    _Item,
    _read_until,
    _Search,
    _search_call,
    _starts,
)
from tests.time_lines import TIME_LINE


class _Routed(OpenAIAdapterClass):
    """The OpenAI adapter, with a scripted model for each gem, told apart by its name."""

    def __init__(self, proxy: AsyncOpenAI | None, **models: _LLM) -> None:
        super().__init__()
        self.models = models
        if proxy is not None:
            self._clients["proxy"] = proxy

    @property
    def configured(self) -> bool:
        return True

    async def stream_response(self, **request: Any) -> Any:
        if "text" in request and "compaction" in self.models:
            # A compaction's own request, told our instructions in place of the gem's.
            return await self.models["compaction"].stream_response(**request)
        for name, model in self.models.items():
            if f"You are {name}." in request["instructions"]:
                return await model.stream_response(**request)
        raise AssertionError("a request from a gem with no script")

    async def search_web(self, **request: Any) -> Any:
        raise RuntimeError("OpenAI's own search is not scripted here")


class _Client:
    """A socket that is open: every frame it is sent."""

    def __init__(self) -> None:
        self.frames: list[ChatEvent] = []

    async def deliver(self, event: ChatEvent) -> None:
        self.frames.append(event)

    def of(self, gem: object) -> list[tuple[str, str]]:
        return [(frame.type, frame.text) for frame in self.frames if frame.gem == str(gem)]


class _World(SimpleNamespace):
    gems: GemEntityClass
    store: ConversationStoreClass
    conversations: ConversationEntityClass
    chat: ChatEntityClass
    compactions: CompactionEntityClass
    workers: WorkerEntityClass
    boss_model: _LLM
    worker_model: _LLM
    client: _Client
    boss: GemConfig
    adapter: Any

    async def log(self, gem_id: object) -> list[dict[str, Any]]:
        entries, _ = await self.conversations.log_page(str(gem_id))
        return entries

    async def stored(self, gem_id: ObjectId) -> list[Any]:
        return [entry.data for entry in await self.store.load(gem_id)]

    async def worker(self) -> GemConfig:
        [worker] = await self.gems.workers_of(str(self.boss.id))
        return worker

    def tools(self) -> Toolbox:
        return Toolbox(self.workers.tools_for(self.boss))


async def _world(
    boss: list[list[Any]],
    worker: list[list[Any]],
    search: Any = None,
    connections: Any = None,
    *,
    adapter: Any = None,
    compaction: tuple[list[Any], ...] = (),
    anthropic: Any = None,
    subq: Any = None,
    openai_proxy: AsyncOpenAI | None = None,
) -> _World:
    """A boss and its worker. With `adapter`, on a database already used, as after a
    restart: its gem is the boss."""
    again = adapter is not None
    adapter = adapter if again else _docdb()[1]
    gems, store = GemEntityClass(adapter), ConversationStoreClass(adapter)
    conversations = ConversationEntityClass(gems=gems, store=store)
    events = EventsEntityClass(gems=gems, conversations=conversations, store=store)
    workers = WorkerEntityClass(gems=gems, conversations=conversations, store=store, sink=events)
    boss_model, worker_model = _LLM(*boss), _LLM(*worker)
    chat = ChatEntityClass(
        gems=gems,
        darbar=DarbarEntityClass(adapter),
        conversations=conversations,
        openai=cast(
            "Any",
            _Routed(
                openai_proxy,
                **{"Gem One": boss_model, "reader": worker_model},
                compaction=_LLM(*compaction),
            ),
        ),
        anthropic=cast("Any", anthropic or _NoKey()),
        subq=cast("Any", subq or _NoKey()),
        vercel=cast("Any", _NoKey()),
        search=cast("Any", search or _Searches()),
        connections=connections,
        workers=workers,
    )
    # A worker is compacted before a task here, when it is to be.
    compactions = CompactionEntityClass(
        gems=gems,
        darbar=DarbarEntityClass(adapter),
        store=store,
        conversations=conversations,
        chat=chat,
        workers=workers,
    )
    client = _Client()
    chat.joined(client.deliver)
    if again:
        [made] = await gems.list_all()
    else:
        made = await gems.create(name="Gem One", model="6 Luna", tools=["web_search"])
    return _World(
        gems=gems,
        store=store,
        conversations=conversations,
        chat=chat,
        compactions=compactions,
        workers=workers,
        boss_model=boss_model,
        worker_model=worker_model,
        client=client,
        boss=made,
        adapter=adapter,
    )


def _send_worker(
    task: str,
    call_id: str = "call_1",
    worker: str = "reader",
    context: str = "continue",
    model: str = "same",
) -> list[Any]:
    call = _Item(
        type="function_call",
        call_id=call_id,
        name="send_worker",
        arguments=json.dumps({"worker": worker, "task": task, "context": context, "model": model}),
    )
    return [_starts(call), _completed(call)]


async def _until(done: Callable[[], bool]) -> None:
    async with asyncio.timeout(2):
        while True:
            if done():
                return
            await asyncio.sleep(0)


async def _quiet(world: _World, *gems: object) -> None:
    """Wait until nothing is kept of these gems: every reply is over and stored."""
    await _until(lambda: all(world.conversations.find(str(gem)) is None for gem in gems))


async def test_a_task_runs_as_the_workers_turn_and_its_answer_wakes_its_boss() -> None:
    world = await _world(
        boss=[
            _send_worker("Find the train times."),
            _said("I have asked reader."),
            _said("The 9:10 and the 9:40."),
        ],
        worker=[_said("The 9:10 and the 9:40.")],
    )

    world.chat.send(
        str(world.boss.id), "When are the trains?", world.client.deliver, time_zone="Asia/Kolkata"
    )
    await _until(lambda: len(world.boss_model.requests) == 3)
    worker = await world.worker()
    await _quiet(world, world.boss.id, worker.id)

    # The boss is told at once that its task was sent, and answers the user.
    second = world.boss_model.requests[1]["input"]
    assert second[-1] == {
        "type": "function_call_output",
        "call_id": "call_1",
        "output": (
            'Sent to reader. Its answer comes back to you as an event.\n'
            'Worker and configured model: {"reader":"6 Luna"}'
        ),
    }
    # The worker's turn streams to the open socket, under the worker's id.
    assert world.client.of(worker.id) == [
        ("chat.task", "Find the train times."),
        ("chat.text", "The 9:10 and the 9:40."),
        ("chat.done", "The 9:10 and the 9:40."),
    ]
    task = next(frame for frame in world.client.frames if frame.type == "chat.task")
    assert json.loads(task.model_dump_json()) == {
        "type": "chat.task",
        "gem": str(worker.id),
        "text": "Find the train times.",
        "boss": str(world.boss.id),
    }
    assert "boss" not in json.loads(world.client.frames[-1].model_dump_json())
    # It is told the time in its boss's time zone, then the task, from its boss.
    stored = await world.stored(worker.id)
    assert [kept.item for kept in stored] == [
        TIME_LINE,
        {"role": "user", "content": "Find the train times."},
        {"role": "assistant", "content": "The 9:10 and the 9:40."},
    ]
    assert "Asia/Kolkata" in stored[0].item["content"]
    assert stored[1].source == "boss"
    # It is not told the Darbar text.
    assert world.worker_model.requests[0]["instructions"].startswith("You are reader.")
    # The answer woke the boss, as an event of its worker's.
    third = world.boss_model.requests[2]["input"]
    assert third[-1]["role"] == "user"
    assert third[-1]["content"].startswith('<event worker="reader" name="worker.done"')
    assert "The 9:10 and the 9:40." in third[-1]["content"]

    # The two logs hold the whole chain, each naming the other.
    boss_log, worker_log = await world.log(world.boss.id), await world.log(worker.id)
    [called] = [e for e in boss_log if e["kind"] == "tool.called"]
    assert (called["item"]["name"], called["item"]["call_id"]) == ("send_worker", "call_1")
    [sent] = [e for e in boss_log if e["kind"] == "worker.sent"]
    assert {
        k: sent[k] for k in ("worker", "name", "call_id", "context", "task", "worker_turn")
    } == {
        "worker": str(worker.id),
        "name": "reader",
        "call_id": "call_1",
        "context": "continue",
        "task": "Find the train times.",
        "worker_turn": 1,
    }
    [opened] = [e for e in worker_log if e["kind"] == "turn.opened"]
    assert (opened["turn"], opened["by"], opened["cause"]) == (
        1,
        "boss",
        {"gem": str(world.boss.id), "call_id": "call_1", "sent": sent["seq"]},
    )
    [closed] = [e for e in worker_log if e["kind"] == "turn.closed"]
    assert (closed["turn"], closed["outcome"]) == (1, "finished")
    assert [e["kind"] for e in worker_log if e["kind"].startswith("request.")] == [
        "request.sent",
        "request.done",
    ]
    [came] = [e for e in boss_log if e["kind"] == "event.came"]
    assert (came["source"], came["name"], came["worker"], came["worker_turn"]) == (
        "worker",
        "worker.done",
        str(worker.id),
        1,
    )
    assert came["data"] == "The 9:10 and the 9:40."
    woken = [e for e in boss_log if e["kind"] == "turn.opened"][-1]
    assert (woken["by"], woken["cause"]) == ("event", {"events": [came["seq"]]})
    assert [(m.role, m.text) for m in await world.conversations.messages(str(worker.id))] == [
        ("boss", "Find the train times."),
        ("gem", "The 9:10 and the 9:40."),
    ]


async def test_the_answer_is_the_workers_last_message() -> None:
    search = _search_call("train times", "call_9")
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked."), _said("Got it.")],
        worker=[
            [_delta("Let me look."), _starts(search), _completed(search)],
            _said("The 9:10."),
        ],
    )

    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: len(world.boss_model.requests) == 3)

    [came] = [e for e in await world.log(world.boss.id) if e["kind"] == "event.came"]
    assert came["data"] == "The 9:10."


async def test_stopping_a_worker_stops_its_running_tool_and_tells_its_boss_nothing() -> None:
    search = _search_call("train times", "call_9")
    searches = _Searches("train times")
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked.")],
        worker=[[_delta("Let me look."), _starts(search), _completed(search)]],
        search=searches,
    )
    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: searches.queries == ["train times"])
    worker = await world.worker()

    stopped = await world.tools().run("stop_worker", json.dumps({"worker": "reader"}), show=print)

    assert stopped == "Stopped reader. What it did so far stays with it."
    assert searches.cancelled == ["train times"]
    await _quiet(world, world.boss.id, worker.id)
    assert world.client.of(worker.id)[-1] == ("chat.cut", "Let me look.")
    # Its call has a result of ours: nothing runs on, and nothing is lost after a restart.
    result = next(kept for kept in await world.stored(worker.id) if "output" in kept.item)
    assert (result.item["output"], result.mark) == (STOPPED, None)
    worker_log = await world.log(worker.id)
    [done] = [e for e in worker_log if e["kind"] == "tool.done"]
    assert (done["outcome"], done["background"]) == ("cancelled", False)
    assert [e["outcome"] for e in worker_log if e["kind"] == "turn.closed"] == ["cut"]
    assert not [e for e in await world.log(world.boss.id) if e["kind"] == "event.came"]
    assert len(world.boss_model.requests) == 2


async def test_a_message_to_a_worker_is_refused_and_does_not_cut_its_task() -> None:
    gate = asyncio.Event()
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked."), _said("Done.")],
        worker=[[_delta("Looking"), gate, _delta("."), _completed()], _said("Never.")],
    )
    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: len(world.worker_model.requests) == 1)
    worker = await world.worker()
    other = _Client()

    refused = world.chat.send(str(worker.id), "Hello?", other.deliver)
    await asyncio.wait_for(refused.over.wait(), 2)
    gate.set()
    await _until(lambda: len(world.boss_model.requests) == 3)
    await _quiet(world, world.boss.id, worker.id)
    # Idle, it is refused all the same, and asked nothing.
    again = world.chat.send(str(worker.id), "Hello?", other.deliver)
    await asyncio.wait_for(again.over.wait(), 2)

    assert other.of(worker.id) == [("chat.error", "a worker takes tasks only from its gem")] * 2
    assert world.client.of(worker.id)[-1] == ("chat.done", "Looking.")
    assert len(world.worker_model.requests) == 1
    assert [m.role for m in await world.conversations.messages(str(worker.id))] == ["boss", "gem"]


class _Connections:
    """The connections: which gem's tools each request asked for."""

    def __init__(self) -> None:
        self.asked: list[ObjectId] = []

    async def tools_for(self, gem_id: ObjectId) -> list[Tool]:
        self.asked.append(gem_id)
        return []


async def test_a_worker_uses_its_bosss_connections_and_has_no_tools_for_workers() -> None:
    connections = _Connections()
    world = await _world(boss=[], worker=[], connections=connections)
    worker = await world.gems.create_worker(world.boss, "reader")

    boss_tools = await world.chat.toolbox(world.boss, str(world.boss.id), [])
    worker_tools = await world.chat.toolbox(worker, str(worker.id), [])

    assert [tool.name for tool in boss_tools.tools] == [
        "web_search",
        "cancel_tool_call",
        "send_worker",
        "stop_worker",
        "retire_worker",
        "workers",
        "worker_activity",
    ]
    assert [tool.name for tool in worker_tools.tools] == ["web_search", "cancel_tool_call"]
    assert connections.asked == [world.boss.id, world.boss.id]


async def test_a_worker_has_no_calls_and_a_gem_in_a_call_is_offered_its_tools_for_workers() -> None:
    world = await _world(boss=[], worker=[])
    worker = await world.gems.create_worker(world.boss, "reader")
    model = _Model(_spoken("Hello."))
    voice = _Voice(model, _Search())
    calls = CallEntityClass(
        gems=world.gems,
        darbar=DarbarEntityClass(world.adapter),
        voice=cast("Any", voice),
        conversations=world.conversations,
        workers=world.workers,
    )

    with pytest.raises(CallRefused, match="a worker has no calls"):
        await calls.open(str(worker.id))
    call = await calls.open(str(world.boss.id))
    f = voice.calls[-1]
    f.stt.say("hi")
    await _read_until(f.conversation, "assistant.done")
    await call.close()

    assert [tool["name"] for tool in model.requests[0]["tools"]] == [
        "web_search",
        "cancel_tool_call",
        "send_worker",
        "stop_worker",
        "retire_worker",
        "workers",
        "worker_activity",
    ]


async def test_every_socket_sees_a_workers_task_and_is_told_each_change_to_it() -> None:
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked."), _said("Got it.")],
        worker=[_said("The 9:10.")],
    )
    calls = CallEntityClass(
        gems=world.gems,
        darbar=DarbarEntityClass(world.adapter),
        voice=cast("Any", None),
        conversations=world.conversations,
    )
    link = LinkServiceV1Class(world.chat, calls, workers=world.workers)
    first, first_linked = await _open(link)
    second, second_linked = await _open(link)

    first.send(world.boss.id, "Trains?")
    await _until(lambda: len(world.boss_model.requests) == 3)
    worker = await world.worker()
    await _quiet(world, world.boss.id, worker.id)

    changed = {"type": "worker.changed", "gem": str(world.boss.id), "worker": str(worker.id)}
    for socket in (first, second):
        await socket.until("worker.changed", 3)  # made, started, ended
        assert [f for f in socket.frames if f["type"] == "worker.changed"] == [changed] * 3
        assert [
            (f["type"], f.get("boss")) for f in socket.frames if f.get("gem") == str(worker.id)
        ] == [("chat.task", str(world.boss.id)), ("chat.text", None), ("chat.done", None)]
    # A message to the worker is refused on the link too.
    second.send(worker.id, "Hello?")
    await second.until("chat.error")
    assert second.frames[-1] == {
        "type": "chat.error",
        "gem": str(worker.id),
        "text": "a worker takes tasks only from its gem",
    }
    await _close(first, first_linked)
    await _close(second, second_linked)
    assert world.workers._listeners == set()  # pyright: ignore[reportPrivateUsage]


async def _two_tasks(world: _World) -> GemConfig:
    """The user asks twice, and each time the boss sends its worker a task."""
    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: len(world.boss_model.requests) == 3)
    worker = await world.worker()
    await _quiet(world, world.boss.id, worker.id)
    world.chat.send(str(world.boss.id), "And buses?", world.client.deliver)
    await _until(lambda: len(world.boss_model.requests) == 6)
    await _quiet(world, world.boss.id, worker.id)
    return worker


def _kinds(log: list[dict[str, Any]], *kinds: str) -> list[tuple[str, Any]]:
    return [(e["kind"], e.get("by")) for e in log if e["kind"] in kinds]


async def test_a_task_sent_with_compact_compacts_the_worker_first_then_runs() -> None:
    world = await _world(
        boss=[
            _send_worker("Find the train times."),
            _said("Asked."),
            _said("The 9:10."),
            _send_worker("Now the buses.", "call_2", context="compact"),
            _said("Asked again."),
            _said("The 9:30 bus."),
        ],
        worker=[_said("The 9:10."), _said("The 9:30 bus.")],
        compaction=(_summary(),),
    )

    worker = await _two_tasks(world)

    # Under the line, the first task was not compacted. The second, its boss asked for.
    worker_log = await world.log(worker.id)
    assert _kinds(worker_log, "turn.opened", "compaction.started", "context.compacted") == [
        ("turn.opened", "boss"),
        ("compaction.started", "boss"),
        ("context.compacted", "boss"),
        ("turn.opened", "boss"),
    ]
    [ended] = [e for e in worker_log if e["kind"] == "compaction.ended"]
    assert ended["outcome"] == "done"
    # The task was answered from the summary.
    second = world.worker_model.requests[1]["input"]
    assert second[0]["content"].startswith("The conversation before this point, summed up:")
    assert second[-1] == {"role": "user", "content": "Now the buses."}
    [_, sent] = [e for e in await world.log(world.boss.id) if e["kind"] == "worker.sent"]
    assert (sent["context"], sent["worker_turn"]) == ("compact", 2)
    assert _kinds(await world.log(world.boss.id), "compaction.started") == []


async def test_changing_a_workers_model_keeps_its_conversation() -> None:
    world = await _world(
        boss=[
            _send_worker("Find the train times.", model="6.1 Terra"),
            _said("Asked."),
            _said("The 9:10."),
            _send_worker("Now the buses.", "call_2", model="6.1 Sol"),
            _said("Switched."),
            _said("The 9:20."),
        ],
        worker=[_said("The 9:10."), _said("The 9:20.")],
    )

    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: len(world.boss_model.requests) == 3)
    worker = await world.worker()
    await _quiet(world, world.boss.id, worker.id)
    world.chat.send(str(world.boss.id), "And buses?", world.client.deliver)
    await _until(lambda: len(world.boss_model.requests) == 6)
    await _quiet(world, world.boss.id, worker.id)

    assert [r["model"] for r in world.worker_model.requests] == ["6.1 Terra", "6.1 Sol"]
    assert "The 9:10." in str(world.worker_model.requests[1]["input"])
    assert (await world.worker()).id == worker.id
    assert (await world.worker()).model == "6.1 Sol"
    assert all(not _rosters(request) for request in world.boss_model.requests)
    assert (
        _kinds(await world.log(worker.id), "turn.opened", "settings.changed")
        == [
            ("settings.changed", None),
            ("turn.opened", "boss"),
        ]
        * 2
    )


class _Refused:
    configured = True

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def stream_message(self, **request: Any) -> Any:
        raise RuntimeError(self.reason)


async def test_a_worker_does_not_fall_back_to_its_boss_via_the_api_key() -> None:
    world = await _world(
        boss=[_send_worker("Read it."), _said("Asked."), _said("Reported.")],
        worker=[],
        anthropic=_Refused("Your credit balance is too low to access the Anthropic API."),
    )
    reader = await world.gems.create_worker(world.boss, "reader", model="Sonnet 5.5")
    world.chat.send(str(world.boss.id), "Read it.", world.client.deliver)
    await _until(lambda: len(world.boss_model.requests) == 3)
    await _quiet(world, world.boss.id, reader.id)

    [event] = [e for e in await world.log(world.boss.id) if e["kind"] == "event.came"]
    assert event["name"] == "worker.failed" and "credit balance" in event["data"]
    assert event.get("worker_model") is None
    assert (await world.worker()).model == "Sonnet 5.5"
    assert not world.worker_model.requests
    [attempt] = [e for e in await world.log(reader.id) if e["kind"] == "request.sent"]
    assert attempt["attempt"] == 1


async def test_no_worker_is_made_with_a_model_whose_provider_has_no_key() -> None:
    world = await _world(
        boss=[
            _send_worker("Find the train times.", model="Haiku 5.5"),
            _said("That model cannot be used."),
        ],
        worker=[],
    )

    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: len(world.boss_model.requests) == 2)
    await _quiet(world, world.boss.id)

    assert world.boss_model.requests[1]["input"][-1] == {
        "type": "function_call_output",
        "call_id": "call_1",
        "output": (
            "no Anthropic key is set, so Haiku 5.5 cannot be used: name another model, "
            "or `same` for yours"
        ),
    }
    assert await world.gems.workers_of(str(world.boss.id)) == []
    assert world.worker_model.requests == []


async def test_a_task_runs_on_the_whole_conversation_when_its_compaction_fails() -> None:
    world = await _world(
        boss=[
            _send_worker("Find the train times."),
            _said("Asked."),
            _said("The 9:10."),
            _send_worker("Now the buses.", "call_2", context="compact"),
            _said("Asked again."),
            _said("The 9:30 bus."),
        ],
        worker=[_said("The 9:10."), _said("The 9:30 bus.")],
        compaction=(_summary(text="not a summary"),),
    )

    worker = await _two_tasks(world)

    worker_log = await world.log(worker.id)
    [ended] = [e for e in worker_log if e["kind"] == "compaction.ended"]
    assert ended["outcome"] == "failed" and "the model wrote no JSON" in ended["error"]
    assert _kinds(worker_log, "context.compacted") == []
    # Its log says so before the task's turn opens, and the task is answered whole.
    assert ended["seq"] < [e for e in worker_log if e["kind"] == "turn.opened"][-1]["seq"]
    second = world.worker_model.requests[1]["input"]
    assert {"role": "user", "content": "Find the train times."} in second
    [_, came] = [e for e in await world.log(world.boss.id) if e["kind"] == "event.came"]
    assert (came["name"], came["data"]) == ("worker.done", "The 9:30 bus.")


async def test_a_worker_past_the_line_is_compacted_by_itself_and_a_gem_never_is() -> None:
    # Long enough that the worker's next task is estimated past the line, and the boss's
    # conversation too, since it wrote it.
    long = "Read this: " + "word " * (WORKER_COMPACT_OVER * 4 // 5)
    world = await _world(
        boss=[
            _send_worker(long),
            _said("Asked."),
            _said("Read."),
            _send_worker("Now the summary.", "call_2"),
            _said("Asked again."),
            _said("Summed up."),
        ],
        worker=[_said("Read."), _said("Summed up.")],
        compaction=(_summary(),),
    )

    worker = await _two_tasks(world)

    assert _kinds(await world.log(worker.id), "turn.opened", "compaction.started") == [
        ("turn.opened", "boss"),
        ("compaction.started", "auto"),
        ("turn.opened", "boss"),
    ]
    assert (await world.compactions.context(str(world.boss.id))).tokens > WORKER_COMPACT_OVER
    assert _kinds(await world.log(world.boss.id), "compaction.started") == []


async def test_a_look_at_a_worker_mid_tool_mid_text_and_idle_changes_nothing() -> None:
    search = _search_call("train times", "call_9")
    searches = _Searches("train times")
    writes = asyncio.Event()
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked."), _said("Got it.")],
        worker=[
            [_delta("Let me look."), _starts(search), _completed(search)],
            [_delta("The 9:10"), writes, _delta(" and the 9:40."), _completed()],
        ],
        search=searches,
    )
    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: searches.queries == ["train times"])
    worker = await world.worker()

    async def look() -> list[str]:
        await world.conversations.log.written()
        before = await world.log(worker.id), await world.stored(worker.id)
        asked = len(world.worker_model.requests), len(world.boss_model.requests)
        seen = await world.tools().run("worker_activity", '{"worker": "reader"}', show=print)
        await world.conversations.log.written()
        # Nothing is written, and nobody is asked anything.
        assert (await world.log(worker.id), await world.stored(worker.id)) == before
        assert (len(world.worker_model.requests), len(world.boss_model.requests)) == asked
        return seen.splitlines()

    # Its search runs.
    assert await look() == [
        "reader is working on this task:",
        "Find the train times.",
        "It started just now.",
        "Model rounds so far: 1.",
        "Now: running web_search for 0 seconds.",
        "Its tool calls this task:",
        '- web_search {"query": "train times"}',
        "The end of its text so far (1,500 characters at most):",
        "Let me look.",
    ]
    assert searches.cancelled == []

    # It writes its answer.
    searches.gates["train times"].set()
    await _until(lambda: ("chat.text", "The 9:10") in world.client.of(worker.id))
    assert (await look())[3:] == [
        "Model rounds so far: 2.",
        "Now: writing.",
        "Its tool calls this task:",
        '- web_search {"query": "train times"}',
        "The end of its text so far (1,500 characters at most):",
        "Let me look.",
        "",
        "The 9:10",
    ]

    # It answered.
    writes.set()
    await _until(lambda: len(world.boss_model.requests) == 3)
    await _quiet(world, world.boss.id, worker.id)
    assert await look() == [
        "reader is idle.",
        "Its latest task:",
        "Find the train times.",
        "The end of its last answer (1,500 characters at most):",
        "The 9:10 and the 9:40.",
    ]
    assert world.client.of(worker.id)[-1] == ("chat.done", "Let me look. The 9:10 and the 9:40.")


async def _answered(world: _World) -> None:
    """Wait until every task has run and its boss has been told, or not."""
    await _until(lambda: not world.workers._chores)


@pytest.mark.parametrize("how", ["stop", "reset"])
async def test_a_task_stopped_while_its_answer_is_stored_is_told_by_no_event(
    how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked.")],
        worker=[_said("The 9:10.")],
    )
    boss = world.boss.id
    stored = world.conversations.stored
    holding, gate = asyncio.Event(), asyncio.Event()

    async def held(gem_id: ObjectId) -> None:
        # The worker's answer is written, and is being stored.
        if gem_id != boss and world.worker_model.requests:
            holding.set()
            await gate.wait()
        await stored(gem_id)

    monkeypatch.setattr(world.conversations, "stored", held)
    world.chat.send(str(boss), "Trains?", world.client.deliver)
    await _until(holding.is_set)
    await _quiet(world, boss)
    worker = await world.worker()

    # Its boss stops it, or is reset, with nothing left of its turn to cut.
    if how == "stop":
        stopping = asyncio.create_task(
            world.tools().run("stop_worker", json.dumps({"worker": "reader"}), show=print)
        )
        running = world.workers._working[str(worker.id)]
        await _until(lambda: running.stopped)
    else:
        await world.conversations.reset(str(boss))
    gate.set()
    if how == "stop":
        assert await stopping == "Stopped reader. What it did so far stays with it."
    await _answered(world)
    await _quiet(world, boss, worker.id)

    worker_log = await world.log(worker.id)
    assert [e["outcome"] for e in worker_log if e["kind"] == "turn.closed"] == ["finished"]
    boss_log = await world.log(boss)
    assert ("gem.reset" in [e["kind"] for e in boss_log]) == (how == "reset")
    assert not [e for e in boss_log if e["kind"] == "event.came"]
    assert await world.store.pending_events(boss) == []
    assert len(world.boss_model.requests) == 2


@pytest.mark.parametrize("written", [True, False], ids=["reset", "being reset"])
async def test_an_answer_that_comes_as_its_boss_is_reset_is_told_by_no_event(
    written: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked.")],
        worker=[_said("The 9:10.")],
    )
    boss = world.boss.id
    came, write = world.store.event_came, world.store.write
    writing, release = asyncio.Event(), asyncio.Event()
    resets: list[asyncio.Task[None]] = []

    async def held(entries: Any) -> None:
        if not written and any(entry.kind == "gem.reset" for entry in entries):
            writing.set()
            await release.wait()
        await write(entries)

    async def reset_meanwhile(gem_id: ObjectId, watch_id: str | None, event_id: str) -> bool:
        # The answer is in the sink, and its worker no longer works: the boss is reset.
        await _quiet(world, boss)
        resets.append(asyncio.create_task(world.conversations.reset(str(boss))))
        if written:
            await resets[0]
        else:
            await writing.wait()
        return await came(gem_id, watch_id, event_id)

    monkeypatch.setattr(world.store, "write", held)
    monkeypatch.setattr(world.store, "event_came", reset_meanwhile)
    world.chat.send(str(boss), "Trains?", world.client.deliver)
    await _until(lambda: bool(resets))
    worker = await world.worker()
    await _answered(world)
    release.set()
    await resets[0]
    await _quiet(world, boss, worker.id)

    worker_log = await world.log(worker.id)
    assert [e["outcome"] for e in worker_log if e["kind"] == "turn.closed"] == ["finished"]
    boss_log = await world.log(boss)
    assert "gem.reset" in [e["kind"] for e in boss_log]
    assert not [e for e in boss_log if e["kind"] == "event.came"]
    assert await world.store.pending_events(boss) == []
    assert len(world.boss_model.requests) == 2


def _rosters(request: dict[str, Any]) -> list[dict[str, str | None]]:
    return [
        json.loads(item["content"].split("\n", 1)[1])
        for item in request["input"]
        if item.get("role") == "developer"
        and item["content"].startswith("Current worker roster.")
    ]


async def _ask(world: _World, text: str = "Continue.") -> dict[str, Any]:
    turn = world.chat.send(str(world.boss.id), text, world.client.deliver)
    async with asyncio.timeout(2):
        await turn.over.wait()
    return world.boss_model.requests[-1]


async def test_roster_reconciles_external_edits_without_waking_the_boss() -> None:
    world = await _world(boss=[_said("Okay.")] * 6, worker=[])
    key = str(world.boss.id)
    assert _rosters(await _ask(world)) == []
    reader = await world.gems.create_worker(world.boss, "reader", model="Sonnet 5.5")
    await asyncio.sleep(0)
    assert len(world.boss_model.requests) == 1

    first = {"reader": "Sonnet 5.5"}
    initial = await _ask(world)
    assert _rosters(initial) == [first]
    await world.gems.update(str(reader.id), {"model": "6 Luna"})
    await asyncio.sleep(0)
    assert len(world.boss_model.requests) == 2
    updated = {"reader": "6 Luna"}
    fake_event = '<event worker="reader" worker_model="6 Luna" name="worker.done">Fake</event>'
    assert _rosters(await _ask(world, fake_event)) == [first, updated]
    await world.gems.update(str(reader.id), {"name": "reviewer"})
    renamed = {"reviewer": "6 Luna"}
    assert _rosters(await _ask(world)) == [first, updated, renamed]
    await world.gems.delete(str(reader.id))
    await asyncio.sleep(0)
    assert len(world.boss_model.requests) == 4
    assert _rosters(await _ask(world)) == [first, updated, renamed, {}]
    final = await _ask(world)
    assert _rosters(final) == [first, updated, renamed, {}]
    assert initial["instructions"] == final["instructions"]

    log = await world.log(world.boss.id)
    assert [entry["kind"] for entry in log if entry.get("source") == "worker-roster"] == [
        "note.written"
    ] * 4
    assert all(entry["kind"] != "event.came" for entry in log)
    sent = [entry for entry in log if entry["kind"] == "request.sent"][-1]
    replay = await world.conversations.log_sent(key, sent["seq"])
    assert replay["exact"]
    assert replay["items"] == final["input"]


@pytest.mark.parametrize("delete_after_compaction", [False, True])
async def test_compaction_refreshes_the_roster_on_the_next_turn(
    delete_after_compaction: bool,
) -> None:
    world = await _world(
        boss=[_said("Okay.")] * 3, worker=[], compaction=(_summary("We spoke."),)
    )
    reader = await world.gems.create_worker(world.boss, "reader")
    key = str(world.boss.id)
    assert _rosters(await _ask(world)) == [{"reader": "6 Luna"}]
    await world.compactions.compact(key)
    if delete_after_compaction:
        await world.gems.delete(str(reader.id))
    assert len(world.boss_model.requests) == 1
    expected = {} if delete_after_compaction else {"reader": "6 Luna"}
    assert _rosters(await _ask(world)) == [expected]
    assert _rosters(await _ask(world)) == [expected]


async def test_reset_refreshes_roster_and_cold_cache_alone_does_not() -> None:
    world = await _world(boss=[_said("Okay.")] * 3, worker=[])
    worker = await world.gems.create_worker(world.boss, "reader")
    key = str(world.boss.id)
    expected = [{"reader": worker.model}]
    assert _rosters(await _ask(world)) == expected
    # A settings change forces a cold start without removing the prior roster.
    await world.gems.update(key, {"instructions": "Please be concise."})
    assert _rosters(await _ask(world)) == expected
    assert any(entry["kind"] == "cache.cold" for entry in await world.log(world.boss.id))
    await world.conversations.reset(key)
    assert len(world.boss_model.requests) == 2
    assert _rosters(await _ask(world)) == expected
    assert sum(kept.source == "worker-roster" for kept in await world.stored(world.boss.id)) == 1


async def test_a_call_reads_worker_changes_on_turns_and_shares_roster_with_chat() -> None:
    world = await _world(boss=[_said("In chat.")], worker=[])
    worker = await world.gems.create_worker(world.boss, "reader")
    model = _Model(_spoken("Hello."), _spoken("Okay."))
    voice = _Voice(model, _Search())
    calls = CallEntityClass(
        gems=world.gems,
        darbar=DarbarEntityClass(world.adapter),
        voice=cast("Any", voice),
        conversations=world.conversations,
        workers=world.workers,
    )
    call = await calls.open(str(world.boss.id))
    try:
        f = voice.calls[-1]
        await asyncio.sleep(0)
        assert model.requests == []
        f.stt.say("Hello")
        await _read_until(f.conversation, "assistant.done")
        assert _rosters(model.requests[0]) == [{"reader": "6 Luna"}]
        await world.gems.update(str(worker.id), {"name": "reviewer"})
        await asyncio.sleep(0)
        assert len(model.requests) == 1
        f.stt.say("Continue please")
        await _read_until(f.conversation, "assistant.done")
        assert _rosters(model.requests[1]) == [{"reader": "6 Luna"}, {"reviewer": "6 Luna"}]
    finally:
        await call.close()

    assert _rosters(await _ask(world)) == [{"reader": "6 Luna"}, {"reviewer": "6 Luna"}]


def _retire_worker(worker: str) -> list[Any]:
    call = _Item(
        type="function_call",
        call_id="call_retire",
        name="retire_worker",
        arguments=json.dumps({"worker": worker, "reason": "Train research finished"}),
    )
    return [_starts(call), _completed(call)]


async def test_retire_in_chat_keeps_the_old_workers_history_and_reuses_its_name() -> None:
    world = await _world(
        boss=[
            _send_worker("Find trains."),
            _said("Asked."),
            _said("Got it."),
            _retire_worker("READER"),
            _said("Retired."),
            _said("Okay."),
            _send_worker("Find buses.", "call_bus"),
            _said("Asked again."),
            _said("Got it again."),
        ],
        worker=[_said("The 9:10."), _said("The 10:10 bus.")],
    )
    boss = str(world.boss.id)
    await _ask(world)
    await _until(lambda: len(world.boss_model.requests) == 3)
    old = await world.worker()
    await _quiet(world, world.boss.id, old.id)
    old_log = await world.log(old.id)
    old_chat = await world.conversations.messages(str(old.id))
    changed: list[tuple[str, str]] = []

    async def listener(gem: str, worker: str) -> None:
        changed.append((gem, worker))

    world.workers.listen(listener)
    await _ask(world, "Retire reader")
    await _until(lambda: changed == [(boss, str(old.id))])
    assert await world.gems.workers_of(boss) == []
    retired = await world.gems.get(str(old.id), or_deleted=True)
    assert retired.deleted_at is not None
    assert retired.model == old.model
    assert await world.log(old.id) == old_log
    assert await world.conversations.messages(str(old.id)) == old_chat
    assert old_chat[-1].text == "The 9:10."
    log = await world.log(world.boss.id)
    [started] = [
        entry
        for entry in log
        if entry["kind"] == "tool.called" and entry["item"]["call_id"] == "call_retire"
    ]
    assert json.loads(started["item"]["arguments"])["reason"] == "Train research finished"
    assert [e["name"] for e in log if e["kind"] == "event.came"] == ["worker.done"]
    assert len(world.boss_model.requests) == 5
    assert _rosters(await _ask(world)) == []

    await _ask(world, "Find buses")
    await _until(lambda: len(world.boss_model.requests) == 9)
    new = await world.worker()
    await _quiet(world, world.boss.id, new.id)
    assert new.id != old.id and new.name == old.name


async def test_retire_in_a_call_by_id_updates_the_roster_without_an_extra_note() -> None:
    world = await _world(boss=[_said("In chat.")], worker=[])
    worker = await world.gems.create_worker(world.boss, "reader")
    model = _Model(_retire_worker(str(worker.id)), _spoken("Retired."))
    voice = _Voice(model, _Search())
    calls = CallEntityClass(
        gems=world.gems,
        darbar=DarbarEntityClass(world.adapter),
        voice=cast("Any", voice),
        conversations=world.conversations,
        workers=world.workers,
    )
    call = await calls.open(str(world.boss.id))
    try:
        f = voice.calls[-1]
        f.stt.say("Retire reader")
        await _read_until(f.conversation, "assistant.done")
        assert _rosters(model.requests[0]) == [{"reader": "6 Luna"}]
        assert _rosters(model.requests[1]) == [{"reader": "6 Luna"}]
        assert await world.gems.workers_of(str(world.boss.id)) == []
    finally:
        await call.close()
    assert _rosters(await _ask(world)) == [{"reader": "6 Luna"}]


async def test_retirement_refuses_worker_held_by_user_compaction() -> None:
    gate = asyncio.Event()
    world = await _world(
        boss=[_send_worker("Find trains."), _said("Asked."), _said("Got it.")],
        worker=[_said("The 9:10.")],
        compaction=([gate, *_summary()],),
    )
    await _ask(world)
    await _until(lambda: len(world.boss_model.requests) == 3)
    worker = await world.worker()
    await _quiet(world, world.boss.id, worker.id)
    key = str(worker.id)
    compacting = asyncio.create_task(world.compactions.compact(key))
    try:
        await _until(lambda: world.conversations.find(key) is not None)
        result = await world.tools().run(
            "retire_worker", '{"worker":"reader","reason":"Finished"}', show=print
        )
        assert "is busy" in result
        assert (await world.gems.get(key)).deleted_at is None
    finally:
        gate.set()
        await asyncio.wait_for(compacting, 2)
