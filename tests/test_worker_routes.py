"""A worker through every layer: its routes, a reset of it, a restart, and its log on the link.

These need chat, the sink, the workers, the compactions and the link together, as the app
makes them (see `test_worker_tasks.py` for the world they run in).
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.entities import gem_ent
from app.entities.call_ent import CallEntityClass
from app.entities.darbar_ent import DarbarEntityClass
from app.entities.worker_ent import LOST
from app.routers.gems.controller import router
from app.routers.gems.models import GemsModels
from app.routers.gems.service import GemsServiceV1Class, get_gems_service_v1
from app.routers.link.service import LinkServiceV1Class
from tests.test_chat import _close, _open, _said
from tests.test_compactions import _summary
from tests.test_voice_conversation import _delta
from tests.test_worker_tasks import _quiet, _send_worker, _two_tasks, _until, _World, _world


def _changes(world: _World) -> list[tuple[str, str]]:
    """What the workers' listeners are told, from here on."""
    told: list[tuple[str, str]] = []

    async def listener(boss: str, worker: str) -> None:
        told.append((boss, worker))

    world.workers.listen(listener)
    return told


async def _a_task_done(world: _World) -> None:
    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: len(world.boss_model.requests) == 3)
    await _quiet(world, world.boss.id, (await world.worker()).id)


async def test_every_route_of_a_gem_works_with_a_workers_id() -> None:
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked."), _said("Got it.")],
        worker=[_said("The 9:10.")],
        compaction=(_summary(),),
    )
    await _a_task_done(world)
    worker = await world.worker()
    key, boss = str(worker.id), str(world.boss.id)
    service = GemsServiceV1Class(
        world.gems, world.conversations, compactions=world.compactions, workers=world.workers
    )
    told = _changes(world)

    assert (await service.get_gem(key)).boss == boss
    tokens = (await service.get_context(key)).tokens
    assert tokens > 0
    # The workers route gives the same estimate.
    [listed] = await service.list_workers(boss)
    assert listed.context_tokens == tokens
    log = await service.get_log(key, before=None, limit=200)
    [request] = [entry for entry in log.entries if entry["kind"] == "request.sent"]
    sent = await service.get_log_sent(key, request["seq"])
    assert sent["exact"] is True
    # Told no Darbar text: only its own name and instructions.
    darbar = next(layer for layer in sent["instructions"] if layer["name"] == "darbar")
    assert darbar["text"] == ""
    assert (await service.get_log_entry(key, request["seq"]))["kind"] == "request.sent"
    compacted = await service.compact_gem(key)
    assert compacted.summary
    changed = await service.update_gem(key, GemsModels.V1.Input.UpdateGem(name="Reader"))
    assert (changed.name, changed.boss) == ("Reader", boss)
    await service.reset_gem(key)
    assert (await service.get_chat(key)).messages == []
    await service.delete_gem(key)
    assert await service.list_workers(boss) == []

    # Compacted, saved, reset and deleted: each told, under its boss.
    await _until(lambda: len(told) == 4)
    assert told == [(boss, key)] * 4


async def test_a_user_who_resets_a_working_worker_has_its_boss_told_it_failed() -> None:
    gate = asyncio.Event()
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked."), _said("It was reset.")],
        worker=[[_delta("Looking"), gate]],
    )
    world.chat.send(str(world.boss.id), "Trains?", world.client.deliver)
    await _until(lambda: len(world.worker_model.requests) == 1)
    worker = await world.worker()

    await world.conversations.reset(str(worker.id))
    await _until(lambda: len(world.boss_model.requests) == 3)
    await _quiet(world, world.boss.id, worker.id)

    [came] = [e for e in await world.log(world.boss.id) if e["kind"] == "event.came"]
    assert (came["name"], came["data"], came["worker_turn"]) == (
        "worker.failed",
        "It was reset before it finished.",
        1,
    )
    assert world.client.of(worker.id)[-1] == ("chat.cut", "Looking…")


async def test_a_task_lost_to_a_restart_wakes_its_boss_once_with_worker_failed() -> None:
    gate = asyncio.Event()
    before = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked.")],
        worker=[[_delta("Looking"), gate]],
    )
    before.chat.send(str(before.boss.id), "Trains?", before.client.deliver)
    await _until(lambda: len(before.worker_model.requests) == 1)
    await _quiet(before, before.boss.id)
    await before.conversations.log.written()
    worker = await before.worker()

    # The backend stops while the worker works, and starts again on the same database.
    after = await _world(boss=[_said("The reader was lost.")], worker=[], adapter=before.adapter)
    await after.workers.resume()
    await after.workers.resume()
    await _until(lambda: len(after.boss_model.requests) == 1)
    await _quiet(after, after.boss.id)

    came = [e for e in await after.log(after.boss.id) if e["kind"] == "event.came"]
    assert [(e["name"], e["data"], e["worker"], e["worker_turn"]) for e in came] == [
        ("worker.failed", LOST, str(worker.id), 1)
    ]
    closed = [e for e in await after.log(worker.id) if e["kind"] == "turn.closed"]
    assert [(e["turn"], e["outcome"], e["error"]) for e in closed] == [(1, "failed", LOST)]
    assert after.boss_model.requests[0]["input"][-1]["content"].startswith(
        '<event worker="reader" name="worker.failed"'
    )
    gate.set()


async def test_a_workers_log_can_be_watched_on_the_link_by_its_id() -> None:
    world = await _world(
        boss=[_send_worker("Find the train times."), _said("Asked."), _said("Got it.")],
        worker=[_said("The 9:10.")],
    )
    worker = await world.gems.create_worker(world.boss, "reader")
    calls = CallEntityClass(
        gems=world.gems,
        darbar=DarbarEntityClass(world.adapter),
        voice=cast("Any", None),
        conversations=world.conversations,
    )
    link = LinkServiceV1Class(world.chat, calls, log=world.conversations.log, workers=world.workers)
    socket, linked = await _open(link)
    socket.raw(json.dumps({"type": "log.watch", "gem": str(worker.id)}))
    await asyncio.sleep(0)

    socket.send(world.boss.id, "Trains?")
    await _until(lambda: len(world.boss_model.requests) == 3)
    await _quiet(world, world.boss.id, worker.id)
    await socket.until("log.entry")

    entries = [f for f in socket.frames if f["type"] == "log.entry"]
    # Only the worker's, as for a gem.
    assert {f["gem"] for f in entries} == {str(worker.id)}
    opened = next(f["entry"] for f in entries if f["entry"]["kind"] == "turn.opened")
    assert (opened["by"], opened["cause"]["gem"]) == ("boss", str(world.boss.id))
    await _close(socket, linked)


async def test_a_worker_compacted_before_its_task_is_told_on_the_link() -> None:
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
    calls = CallEntityClass(
        gems=world.gems,
        darbar=DarbarEntityClass(world.adapter),
        voice=cast("Any", None),
        conversations=world.conversations,
    )
    link = LinkServiceV1Class(world.chat, calls, workers=world.workers)
    socket, linked = await _open(link)

    worker = await _two_tasks(world)

    # Made, started and ended, then started, compacting, compacted and ended.
    changed = {"type": "worker.changed", "gem": str(world.boss.id), "worker": str(worker.id)}
    await socket.until("worker.changed", 7)
    assert [f for f in socket.frames if f["type"] == "worker.changed"] == [changed] * 7
    compacted = [e for e in await world.log(worker.id) if e["kind"] == "compaction.started"]
    assert [e["by"] for e in compacted] == ["boss"]
    await _close(socket, linked)


async def test_retired_workers_route_returns_configs_even_after_boss_deletion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await _world(boss=[], worker=[])
    boss = str(world.boss.id)
    older = await world.gems.create_worker(world.boss, "older")
    newer = await world.gems.create_worker(world.boss, "newer")
    cascade = await world.gems.create_worker(world.boss, "cascade")
    other = await world.gems.create(name="Other")
    foreign = await world.gems.create_worker(other, "foreign")
    at = datetime(2026, 1, 1, tzinfo=UTC)

    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at

    monkeypatch.setattr(gem_ent, "datetime", FrozenClock)
    service = GemsServiceV1Class(world.gems, world.conversations, workers=world.workers)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_gems_service_v1] = lambda: service
    base = f"/v1/gems/{boss}/workers"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(base + "/retired")).json() == []
        assert (await client.delete(f"/v1/gems/{foreign.id}")).status_code == 204
        assert (await client.delete(f"/v1/gems/{older.id}")).status_code == 204
        at += timedelta(milliseconds=1)
        result = await world.tools().run(
            "retire_worker", '{"worker":"newer","reason":"Done"}', show=print
        )
        assert result.startswith("Retired newer.")
        expected = [(await client.get(f"/v1/gems/{w.id}")).json() for w in (newer, older)]
        assert [(w["name"], w["boss"], w["model"]) for w in expected] == [
            ("newer", boss, newer.model),
            ("older", boss, older.model),
        ]
        assert all(w["deleted_at"] for w in expected)
        assert (await client.get(base + "/retired")).json() == expected
        assert [w["id"] for w in (await client.get(base)).json()] == [str(cascade.id)]

        # The cascade starts in the very same millisecond as the latest retirement.
        assert (await client.delete(f"/v1/gems/{boss}")).status_code == 204
        assert (await client.get(base + "/retired")).json() == expected
        assert [w["id"] for w in (await client.get(base)).json()] == [str(cascade.id)]
        missing = await client.get("/v1/gems/missing/workers/retired")
        assert missing.status_code == 404
