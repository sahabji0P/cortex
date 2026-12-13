"""A deleted gem through every layer: kept and read, never run, written to or woken.

A deleted gem is kept, with its workers and their logs (see `gem_ent.py`). Its routes
that read still answer. Everything that changes or runs it takes it for a gem that is
not there: the routes that change it, a message, a call, an event, a task, a restart.
"""

import asyncio
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from app.core.errors import NotFoundError
from app.entities.chat_ent import ChatEntityClass
from app.entities.conversation_ent import ConversationEntityClass
from app.entities.conversation_store import ConversationStoreClass
from app.entities.darbar_ent import DarbarEntityClass
from app.entities.events_ent import EventsEntityClass
from app.entities.gem_ent import GemEntityClass
from app.entities.gem_event import GemEvent
from app.entities.worker_ent import WorkerEntityClass
from app.routers.gems.models import GemsModels
from app.routers.gems.service import GemsServiceV1Class
from tests.test_chat import _LLM, _NoKey, _said
from tests.test_compactions import _summary
from tests.test_gem_events import _fields
from tests.test_link_call import _close, _open, _setup
from tests.test_voice_conversation import _delta
from tests.test_worker_tasks import _quiet, _send_worker, _until, _World, _world


def _service(world: _World) -> GemsServiceV1Class:
    return GemsServiceV1Class(
        world.gems, world.conversations, compactions=world.compactions, workers=world.workers
    )


async def _a_task_done(world: _World) -> None:
    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: len(world.boss_model.requests) == 3)
    await _quiet(world, world.boss.id, (await world.worker()).id)
    await world.conversations.log.written()


async def test_a_deleted_gem_is_read_by_its_routes_with_its_workers_and_their_logs() -> None:
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked."), _said("The 9:10.")],
        worker=[_said("The 9:10.")],
        compaction=(_summary(),),
    )
    await _a_task_done(world)
    worker = await world.worker()
    service = _service(world)
    boss, key = str(world.boss.id), str(worker.id)
    log_before = await service.get_log(boss, before=None, limit=500)
    chat_before = await service.get_chat(boss)

    await service.delete_gem(boss)

    # Out of the gem list, and in the list of those deleted, with when.
    assert await service.list_gems() == []
    [deleted] = await service.list_deleted_gems()
    assert deleted.id == boss
    assert deleted.deleted_at is not None
    assert await service.get_gem(boss) == deleted
    assert (await service.get_gem(key)).deleted_at is not None
    # Its conversation and its log are as they were.
    assert await service.get_chat(boss) == chat_before
    assert await service.get_log(boss, before=None, limit=500) == log_before
    [request] = [e for e in log_before.entries if e["kind"] == "request.sent"][:1]
    assert (await service.get_log_entry(boss, request["seq"]))["kind"] == "request.sent"
    assert (await service.get_log_sent(boss, request["seq"]))["exact"] is True
    assert (await service.get_context(boss)).tokens > 0
    # Its workers, deleted with it, with theirs.
    [listed] = await service.list_workers(boss)
    assert (listed.id, listed.state, listed.turns) == (key, "idle", 1)
    assert listed.context_tokens == (await service.get_context(key)).tokens
    worker_log = await service.get_log(key, before=None, limit=500)
    assert "request.done" in [entry["kind"] for entry in worker_log.entries]


async def test_a_deleted_gem_lists_only_the_workers_deleted_with_it() -> None:
    world = await _world(boss=[], worker=[])
    service = _service(world)
    boss = str(world.boss.id)
    reader = await world.gems.create_worker(world.boss, "reader")
    writer = await world.gems.create_worker(world.boss, "writer")
    # One deleted on its own first: it left the gem's list then, and stays out of it.
    await service.delete_gem(str(writer.id))

    await service.delete_gem(boss)

    assert [worker.id for worker in await service.list_workers(boss)] == [str(reader.id)]
    # Each is still read by its own id.
    assert (await service.get_gem(str(writer.id))).deleted_at is not None


@pytest.mark.parametrize("whose", ["boss", "worker"])
async def test_nothing_changes_or_runs_a_deleted_gem(whose: str) -> None:
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked."), _said("The 9:10.")],
        worker=[_said("The 9:10.")],
        compaction=(_summary(),),
    )
    await _a_task_done(world)
    worker = await world.worker()
    service = _service(world)
    gem_id = str(world.boss.id if whose == "boss" else worker.id)
    await service.delete_gem(gem_id)
    log = await service.get_log(gem_id, before=None, limit=500)

    for changing in (
        service.update_gem(gem_id, GemsModels.V1.Input.UpdateGem(name="Gem Four")),
        service.delete_gem(gem_id),
        service.reset_gem(gem_id),
        service.compact_gem(gem_id),
    ):
        with pytest.raises(NotFoundError):
            await changing
    # A message to it is answered as one to a gem that is not there.
    turn = world.chat.send(gem_id, "Hello?", world.client.deliver)
    await asyncio.wait_for(turn.over.wait(), 2)
    assert world.client.of(gem_id)[-1] == ("chat.error", "unknown gem")
    # So is an event, which the sink refuses.
    sink = EventsEntityClass(gems=world.gems, conversations=world.conversations, store=world.store)
    event = GemEvent(
        gem_id=world.boss.id if whose == "boss" else worker.id,
        watch_id="w1",
        source="webhook",
        name="push",
        about="the main branch",
        data="",
        at=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    )
    with pytest.raises(NotFoundError):
        await sink.arrived(event)
    await world.conversations.log.written()

    # Nothing of it was asked of a model, and nothing written in its log.
    assert len(world.boss_model.requests) == 3
    assert len(world.worker_model.requests) == 1
    assert await service.get_log(gem_id, before=None, limit=500) == log


async def test_a_deleted_workers_name_is_free_for_its_gems_next_task() -> None:
    world = await _world(
        boss=[
            _send_worker("Find the train times."),
            _said("Asked."),
            _said("The 9:10."),
            _send_worker("Now the buses.", "call_2"),
            _said("Asked again."),
            _said("The 9:30 bus."),
        ],
        worker=[_said("The 9:10."), _said("The 9:30 bus.")],
    )
    await _a_task_done(world)
    first = await world.worker()
    await _service(world).delete_gem(str(first.id))

    world.chat.send(str(world.boss.id), "And buses?", world.client.deliver)
    await _until(lambda: len(world.boss_model.requests) == 6)
    second = await world.worker()
    await _quiet(world, world.boss.id, second.id)

    # A new worker of the same name, which starts with nothing of the first one's.
    assert second.id != first.id
    assert second.name == first.name
    assert [m.role for m in await world.conversations.messages(str(second.id))] == ["boss", "gem"]
    workers = await world.gems.workers_of(str(world.boss.id), or_deleted=True)
    assert [worker.id for worker in workers] == [second.id, first.id]


async def test_a_message_and_a_call_to_a_deleted_gem_are_refused_and_its_log_watched() -> None:
    setup = await _setup()
    socket, linked = await _open(setup)
    await setup.chat.gems.delete(str(setup.gem.id))

    socket.send(type="chat.send", gem=str(setup.gem.id), text="hello")
    await socket.until("chat.error")
    setup.start(socket)
    await socket.until("call.refused")
    socket.send(type="log.watch", gem=str(setup.gem.id))
    await asyncio.sleep(0)

    assert socket.frame("chat.error") == {
        "type": "chat.error",
        "gem": str(setup.gem.id),
        "text": "unknown gem",
    }
    assert socket.frame("call.refused") == {"type": "call.refused", "text": "unknown gem"}
    assert setup.voice.asked == []
    # Watching its log is taken as for any gem: nothing says it is not there.
    assert socket.types() == ["link.ready", "chat.error", "call.refused"]
    await _close(socket, linked)


async def test_a_restart_takes_up_nothing_of_a_deleted_gem() -> None:
    gate = asyncio.Event()
    before = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked.")],
        worker=[[_delta("Looking"), gate]],
    )
    before.chat.send(str(before.boss.id), "Trains?", before.client.deliver)
    await _until(lambda: len(before.worker_model.requests) == 1)
    await _quiet(before, before.boss.id)
    worker = await before.worker()
    log = before.conversations.log
    # An event written down and never told, as when the backend stopped in between.
    await log.record_event(before.boss.id, _fields("push"))
    await log.written()
    # The gem is deleted and the backend stops at once: the worker's turn is left open.
    await GemEntityClass(before.adapter).delete(str(before.boss.id))
    worker_log = await before.log(worker.id)
    boss_log = await before.log(before.boss.id)

    # New entities over the same database, as after a restart.
    adapter: Any = before.adapter
    gems, store = GemEntityClass(adapter), ConversationStoreClass(adapter)
    conversations = ConversationEntityClass(gems=gems, store=store)
    events = EventsEntityClass(gems=gems, conversations=conversations, store=store)
    workers = WorkerEntityClass(gems=gems, conversations=conversations, store=store, sink=events)
    model = _LLM()
    ChatEntityClass(
        gems=gems,
        darbar=DarbarEntityClass(adapter),
        conversations=conversations,
        openai=cast("Any", model),
        anthropic=cast("Any", _NoKey()),
        subq=cast("Any", _NoKey()),
        vercel=cast("Any", _NoKey()),
        search=cast("Any", None),
        workers=workers,
    )
    await events.resume()
    await workers.resume()
    await asyncio.sleep(0)
    await conversations.log.written()

    # Nobody is woken or told, and nothing is written in either log.
    assert model.requests == []
    assert conversations.find(str(before.boss.id)) is None
    assert (await conversations.log_page(str(worker.id)))[0] == worker_log
    assert (await conversations.log_page(str(before.boss.id)))[0] == boss_log
    gate.set()


async def test_a_worker_deleted_while_it_works_has_its_task_written_down_as_cut() -> None:
    gate = asyncio.Event()
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked."), _said("It was deleted.")],
        worker=[[_delta("Looking"), gate]],
    )
    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: len(world.worker_model.requests) == 1)
    worker = await world.worker()

    await _service(world).delete_gem(str(worker.id))
    await _until(lambda: len(world.boss_model.requests) == 3)
    await _quiet(world, world.boss.id, worker.id)
    await world.conversations.log.written()

    # Its log is kept, its turn closed: what it had written so far stays with it.
    closed = [e for e in await world.log(worker.id) if e["kind"] == "turn.closed"]
    assert [(e["turn"], e["outcome"]) for e in closed] == [(1, "cut")]
    assert await world.conversations.messages(str(worker.id)) != []
    [came] = [e for e in await world.log(world.boss.id) if e["kind"] == "event.came"]
    assert (came["name"], came["data"]) == ("worker.failed", "It was deleted before it finished.")


async def test_a_reply_that_runs_on_after_its_gem_is_deleted_makes_no_worker() -> None:
    gate = asyncio.Event()
    world = await _world(
        boss=[[gate, *_send_worker("Find the train times.")], _said("Could not.")],
        worker=[],
    )
    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: len(world.boss_model.requests) == 1)

    await _service(world).delete_gem(str(world.boss.id))
    gate.set()
    await _until(lambda: len(world.boss_model.requests) == 2)
    await _quiet(world, world.boss.id)

    assert await world.gems.workers_of(str(world.boss.id), or_deleted=True) == []
    [result] = [
        item
        for item in world.boss_model.requests[1]["input"]
        if item.get("type") == "function_call_output"
    ]
    assert result["output"] == "No task was sent: you have been deleted."
