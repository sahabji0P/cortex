"""A gem's workers: sending them tasks, stopping them, and what their boss is told.

Here a task's turn is faked (`_Turn`): what runs it in a worker's conversation is chat's,
and is tested with chat. What is tested here is the worker entity around it: which tasks
are sent and refused, what is written down in the boss's log, what the boss is told,
and what a restart leaves.
"""

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from bson import ObjectId

from app.core.errors import ConflictError, NotFoundError, UpstreamError
from app.entities.compaction import WORKER_COMPACT_OVER, Compacted
from app.entities.conversation_ent import ConversationEntityClass
from app.entities.conversation_store import ConversationStoreClass, LogEntry
from app.entities.gem_ent import GemConfig, GemEntityClass
from app.entities.gem_event import GemEvent
from app.entities.gem_log import Cause
from app.entities.model import MODELS
from app.entities.tools import Toolbox
from app.entities.worker_ent import LOST, MOST_WORKING, Task, Worked, WorkerEntityClass
from app.entities.written_ent import CallSeen, Progress
from app.routers.gems.service import GemsServiceV1Class
from tests.test_chat import _docdb


class _Turn:
    """A task's turn in the worker's conversation, ended by the test."""

    def __init__(self, task: Task) -> None:
        self.task = task
        self.over = asyncio.Event()
        self.worked: Worked | None = None
        self.stopped = False
        # How far it has got, as the test says.
        self.seen: Progress | None = None
        # The boss's `worker.sent`, written as the turn opens, as chat writes it.
        self.sent = task.sent(7)

    def progress(self) -> Progress | None:
        return self.seen

    def stop(self) -> None:
        self.stopped = True
        self.end(Worked("cut", "", 7))

    def end(self, worked: Worked) -> None:
        if not self.over.is_set():
            self.worked = worked
            self.over.set()


@dataclass(frozen=True, slots=True)
class _Size:
    tokens: int


class _Compactions:
    """The compactions: who asked for each, and how many tasks had begun by then."""

    def __init__(self, turns: list[_Turn]) -> None:
        self.turns = turns
        self.tokens = 1_000
        self.fails: Exception | None = None
        # Holds a compaction until it is set, if it is given.
        self.gate: asyncio.Event | None = None
        self.asked: list[tuple[str, str, int]] = []
        self.measured: list[str] = []

    async def compact(self, gem_id: str, *, by: str = "user") -> Compacted:
        self.asked.append((gem_id, by, len(self.turns)))
        if self.gate is not None:
            await self.gate.wait()
        if self.fails is not None:
            raise self.fails
        return Compacted("Summed up.", 1)

    async def context(self, gem_id: str) -> _Size:
        self.measured.append(gem_id)
        return _Size(self.tokens)


class _Sink:
    """The event sink: what each boss is told."""

    def __init__(self) -> None:
        self.events: list[GemEvent] = []
        self.ids: set[str] = set()

    async def arrived(self, event: GemEvent) -> bool:
        if event.event_id is not None and event.event_id in self.ids:
            return False
        if event.event_id is not None:
            self.ids.add(event.event_id)
        self.events.append(event)
        return True


class _World(SimpleNamespace):
    gems: GemEntityClass
    store: ConversationStoreClass
    conversations: ConversationEntityClass
    workers: WorkerEntityClass
    sink: _Sink
    turns: list[_Turn]
    compactions: _Compactions
    told: list[tuple[str, str]]
    boss: GemConfig
    docdb: Any

    def tools(self, gem: GemConfig | None = None) -> Toolbox:
        return Toolbox(self.workers.tools_for(gem or self.boss))

    async def send(
        self,
        worker: str,
        task: str = "Find it.",
        context: str = "continue",
        model: str = "same",
    ) -> str:
        arguments = json.dumps({"worker": worker, "task": task, "context": context, "model": model})
        result = await self.tools().run("send_worker", arguments, show=print, call_id="call_1")
        await asyncio.sleep(0)
        return result

    async def stop(self, worker: str) -> str:
        return await self.tools().run("stop_worker", json.dumps({"worker": worker}), show=print)

    async def log(self, gem_id: ObjectId) -> list[dict[str, Any]]:
        entries, _ = await self.conversations.log_page(str(gem_id))
        return entries


async def _world() -> _World:
    docdb, adapter = _docdb()
    gems, store = GemEntityClass(adapter), ConversationStoreClass(adapter)
    conversations = ConversationEntityClass(gems=gems, store=store)
    sink = _Sink()
    workers = WorkerEntityClass(gems=gems, conversations=conversations, store=store, sink=sink)
    turns: list[_Turn] = []

    def run(task: Task) -> _Turn:
        turns.append(_Turn(task))
        return turns[-1]

    workers.run_tasks_with(run)
    compactions = _Compactions(turns)
    workers.compact_with(compactions)
    told: list[tuple[str, str]] = []

    async def listener(boss: str, worker: str) -> None:
        told.append((boss, worker))

    workers.listen(listener)
    boss = await gems.create(name="Gem One", model="Opus 5.5", tools=["web_search"])
    await conversations.log.open(boss.id)
    return _World(
        gems=gems,
        store=store,
        conversations=conversations,
        workers=workers,
        sink=sink,
        turns=turns,
        compactions=compactions,
        told=told,
        boss=boss,
        docdb=docdb,
    )


async def _until(done: Callable[[], bool]) -> None:
    async with asyncio.timeout(2):
        while True:
            if done():
                return
            await asyncio.sleep(0)


async def test_a_task_makes_its_worker_runs_at_once_and_its_answer_is_told_to_its_boss() -> None:
    world = await _world()
    world.conversations.told_time_zone(str(world.boss.id), "Asia/Kolkata")

    result = await world.send("reader", "Find the train times.")

    assert result == (
        'Sent to reader. Its answer comes back to you as an event.\n'
        'Worker and configured model: {"reader":"Opus 5.5"}'
    )
    [worker] = await world.gems.workers_of(str(world.boss.id))
    await _until(lambda: len(world.turns) == 1)
    task = world.turns[0].task
    assert (task.worker.id, task.boss.id, task.text) == (
        worker.id,
        world.boss.id,
        "Find the train times.",
    )
    assert (task.call_id, task.context, task.time_zone) == ("call_1", "continue", "Asia/Kolkata")
    # The boss's log says it sent it, naming the worker's turn.
    sent = [e for e in await world.log(world.boss.id) if e["kind"] == "worker.sent"]
    assert sent == [
        {
            "seq": world.turns[0].sent,
            "at": sent[0]["at"],
            "kind": "worker.sent",
            "turn": None,
            "worker": str(worker.id),
            "name": "reader",
            "call_id": "call_1",
            "context": "continue",
            "task": "Find the train times.",
            "worker_turn": 7,
        }
    ]
    assert world.sink.events == []

    world.turns[0].end(Worked("done", "The 9:10 and the 9:40.", 7))
    await _until(lambda: len(world.sink.events) == 1)

    [event] = world.sink.events
    assert (event.gem_id, event.watch_id, event.source, event.name) == (
        world.boss.id,
        None,
        "worker",
        "worker.done",
    )
    assert (event.about, event.data) == ("reader", "The 9:10 and the 9:40.")
    assert (event.worker, event.worker_turn, event.event_id) == (
        str(worker.id),
        7,
        f"worker:{worker.id}:7",
    )
    # Made, started, and ended: each told.
    await _until(lambda: len(world.told) == 3)
    assert world.told == [(str(world.boss.id), str(worker.id))] * 3


async def test_a_new_worker_is_made_with_the_model_its_task_names_or_its_bosss() -> None:
    world = await _world()

    await world.send("reader", model="Haiku 5.5")
    await world.send("writer")

    reader = await world.gems.worker_named(str(world.boss.id), "reader")
    writer = await world.gems.worker_named(str(world.boss.id), "writer")
    assert reader is not None and writer is not None
    assert (reader.model, writer.model) == ("Haiku 5.5", "Opus 5.5")
    await _until(lambda: len(world.turns) == 2)
    assert [turn.task.worker.model for turn in world.turns] == ["Haiku 5.5", "Opus 5.5"]


async def test_same_keeps_the_saved_model_and_an_explicit_switch_persists() -> None:
    world = await _world()
    await world.send("reader", model="Haiku 5.5")
    await _until(lambda: len(world.turns) == 1)
    world.turns[0].end(Worked("done", "Found.", 7))
    await _until(lambda: len(world.sink.events) == 1)

    # `same` is its own model, not its boss's, and so is its own by name.
    await world.send("reader")
    await _until(lambda: len(world.turns) == 2)
    assert world.turns[1].task.worker.model == "Haiku 5.5"
    world.turns[1].end(Worked("done", "Found.", 9))
    await _until(lambda: len(world.sink.events) == 2)
    assert (await world.send("reader", model="Haiku 5.5")).startswith("Sent to reader.")
    await _until(lambda: len(world.turns) == 3)
    world.turns[2].end(Worked("done", "Found.", 11))
    await _until(lambda: len(world.sink.events) == 3)

    original = world.turns[0].task.worker
    world.workers.check_models_with(lambda name: "no key" if name == "Sonnet 5.5" else None)
    assert "unchanged" in await world.send("reader", model="Sonnet 5.5")
    assert (await world.gems.get(str(original.id))).model == "Haiku 5.5"
    assert len(world.turns) == 3
    world.workers.check_models_with(lambda name: None)
    result = await world.send("reader", model="Sonnet 5.5")
    assert "Switched from Haiku 5.5 to Sonnet 5.5" in result
    await _until(lambda: len(world.turns) == 4)
    assert world.turns[-1].task.worker.id == original.id
    assert (await world.gems.get(str(original.id))).model == "Sonnet 5.5"
    world.turns[-1].end(Worked("done", "Found.", 12))
    await _until(lambda: len(world.sink.events) == 4)
    await world.send("reader")
    await _until(lambda: len(world.turns) == 5)
    assert world.turns[-1].task.worker.model == "Sonnet 5.5"


async def test_no_worker_is_made_with_a_model_that_cannot_be_used() -> None:
    world = await _world()
    world.workers.check_models_with(lambda name: "no key is set" if name == "Haiku 5.5" else None)

    result = await world.send("reader", model="Haiku 5.5")

    assert result == "no key is set: name another model, or `same` for yours"
    assert world.turns == []
    assert await world.gems.workers_of(str(world.boss.id)) == []
    # Another model makes it, and so does its boss's.
    assert (await world.send("reader", model="Sonnet 5.5")).startswith("Sent to reader.")
    assert (await world.send("writer")).startswith("Sent to writer.")


async def test_a_task_can_name_every_model_and_all_its_arguments_are_required() -> None:
    world = await _world()

    [send, *_] = world.workers.tools_for(world.boss)

    properties = cast("dict[str, dict[str, Any]]", send.spec.parameters["properties"])
    assert properties["model"]["enum"] == ["same", *(m.name for m in MODELS)]
    # A model's name does not say its provider, so the description does: a model asked
    # to switch a worker to SubQ has said no SubQ model was offered, listing Savant 1.4.
    description = properties["model"]["description"]
    assert all(f"{info.provider}'s" in description for info in MODELS)
    # A strict tool's every argument is required.
    assert send.spec.strict
    assert send.spec.parameters["required"] == list(properties)


async def test_a_worker_still_working_is_refused_another_task() -> None:
    world = await _world()
    await world.send("reader")

    assert await world.send("Reader", "Another.") == (
        "reader is still working on its last task: stop it, or wait for its answer"
    )
    assert len(world.turns) == 1
    world.turns[0].end(Worked("done", "Done.", 7))
    await _until(lambda: len(world.sink.events) == 1)
    assert (await world.send("reader", "Another.")).startswith("Sent to reader.")
    assert len(await world.gems.workers_of(str(world.boss.id))) == 1


async def test_at_most_four_of_a_gems_workers_work_at_once() -> None:
    world = await _world()
    other = await world.gems.create(name="Gem Two")

    # Sent in one round, as parallel tool calls are: each is claimed in turn.
    results = await asyncio.gather(*(world.send(f"w{n}") for n in range(MOST_WORKING + 1)))

    assert sum(result.startswith("Sent to") for result in results) == MOST_WORKING
    assert (
        results.count(
            f"You have {MOST_WORKING} workers working already: wait for an answer, or stop one"
        )
        == 1
    )
    # Another gem's workers are its own.
    assert (
        await world.tools(other).run(
            "send_worker",
            json.dumps({"worker": "w0", "task": "x", "context": "continue"}),
            show=print,
        )
    ).startswith("Sent to w0.")


async def test_stopping_a_worker_cuts_its_task_and_its_boss_is_told_by_no_event() -> None:
    world = await _world()
    await world.send("reader")
    await _until(lambda: len(world.turns) == 1)

    assert await world.stop("READER") == "Stopped reader. What it did so far stays with it."
    assert world.turns[0].stopped
    await asyncio.sleep(0)
    assert world.sink.events == []
    assert await world.stop("reader") == "reader is not working on anything."
    assert await world.stop("writer") == "stop_worker failed: You have no worker called 'writer'"


async def test_a_task_that_failed_is_told_with_why() -> None:
    world = await _world()
    await world.send("reader")
    await _until(lambda: len(world.turns) == 1)

    world.turns[0].end(Worked("failed", "reply failed: the model is down", 7))
    await _until(lambda: len(world.sink.events) == 1)

    assert (world.sink.events[0].name, world.sink.events[0].data) == (
        "worker.failed",
        "reply failed: the model is down",
    )


async def test_a_task_cut_by_a_reset_or_a_delete_of_its_worker_is_told_as_failed() -> None:
    world = await _world()
    await world.send("reader")
    await world.send("writer")
    await _until(lambda: len(world.turns) == 2)
    reader, writer = (turn.task.worker for turn in world.turns)

    # The user resets one in the app: its turn is cut, as a new message cuts a reply.
    world.turns[0].end(Worked("cut", "", 7))
    await world.gems.delete(str(writer.id))
    await _until(lambda: len(world.sink.events) == 2)

    assert sorted((event.about, event.data) for event in world.sink.events) == [
        ("reader", "It was reset before it finished."),
        ("writer", "It was deleted before it finished."),
    ]
    assert world.turns[1].stopped
    assert reader.boss == str(world.boss.id)


async def test_a_reset_of_the_boss_stops_its_workers_and_keeps_them_and_tells_nobody() -> None:
    world = await _world()
    await world.send("reader")
    await _until(lambda: len(world.turns) == 1)

    await world.conversations.reset(str(world.boss.id))
    await asyncio.sleep(0)

    assert world.turns[0].stopped
    assert world.sink.events == []
    assert [worker.name for worker in await world.gems.workers_of(str(world.boss.id))] == ["reader"]


async def test_a_fresh_task_resets_the_worker_before_it_runs() -> None:
    world = await _world()
    await world.send("reader")
    await _until(lambda: len(world.turns) == 1)
    world.turns[0].end(Worked("done", "Done.", 7))
    await _until(lambda: len(world.sink.events) == 1)
    worker = world.turns[0].task.worker

    await world.send("reader", "Start again.", "fresh")
    await _until(lambda: len(world.turns) == 2)

    assert world.turns[1].task.context == "fresh"
    assert [e["kind"] for e in await world.log(worker.id)] == ["gem.reset"]


async def test_a_task_sent_with_compact_compacts_its_worker_first_then_runs() -> None:
    world = await _world()

    await world.send("reader", "Carry on.", "compact")
    await _until(lambda: len(world.turns) == 1)

    worker = world.turns[0].task.worker
    # Compacted as its boss asked, before its task began, and never measured for it.
    assert world.compactions.asked == [(str(worker.id), "boss", 0)]
    assert world.compactions.measured == []
    assert world.turns[0].task.context == "compact"


@pytest.mark.parametrize(
    "failure",
    [ConflictError("nothing to compact"), UpstreamError("the summary could not be written")],
)
async def test_a_task_runs_all_the_same_when_its_worker_cannot_be_compacted(
    failure: Exception,
) -> None:
    world = await _world()
    world.compactions.fails = failure

    await world.send("reader", "Carry on.", "compact")
    await _until(lambda: len(world.turns) == 1)

    assert [by for _, by, _ in world.compactions.asked] == ["boss"]
    world.turns[0].end(Worked("done", "Done.", 7))
    await _until(lambda: len(world.sink.events) == 1)
    assert world.sink.events[0].name == "worker.done"


@pytest.mark.parametrize(
    ("tokens", "compacted"), [(WORKER_COMPACT_OVER + 1, ["auto"]), (WORKER_COMPACT_OVER, [])]
)
async def test_a_worker_past_the_line_is_compacted_by_itself_before_its_task(
    tokens: int, compacted: list[str]
) -> None:
    world = await _world()
    world.compactions.tokens = tokens

    await world.send("reader")
    await _until(lambda: len(world.turns) == 1)

    worker = world.turns[0].task.worker
    assert world.compactions.measured == [str(worker.id)]
    assert [(gem, by, began) for gem, by, began in world.compactions.asked] == [
        (str(worker.id), by, 0) for by in compacted
    ]


async def test_a_fresh_task_is_neither_measured_nor_compacted() -> None:
    world = await _world()
    world.compactions.tokens = WORKER_COMPACT_OVER * 2

    await world.send("reader", "Start again.", "fresh")
    await _until(lambda: len(world.turns) == 1)

    assert (world.compactions.measured, world.compactions.asked) == ([], [])


async def test_a_worker_stopped_while_it_is_compacted_does_not_begin_its_task() -> None:
    world = await _world()
    world.compactions.gate = gate = asyncio.Event()
    await world.send("reader", "Carry on.", "compact")
    await _until(lambda: len(world.compactions.asked) == 1)

    # Nothing cuts a compaction: the stop is answered once it is over.
    stopping = asyncio.create_task(world.stop("reader"))
    await asyncio.sleep(0)
    assert not stopping.done()
    gate.set()

    assert await stopping == "Stopped reader. What it did so far stays with it."
    assert world.turns == []
    assert world.sink.events == []


async def test_a_worker_is_listed_as_compacting_while_it_is_compacted_before_its_task() -> None:
    world = await _world()
    world.compactions.gate = gate = asyncio.Event()
    await world.send("reader", "Carry on.", "compact")
    await _until(lambda: len(world.compactions.asked) == 1)

    [state] = await world.workers.list_for(str(world.boss.id))
    assert (state.state, state.task) == ("compacting", "Carry on.")

    gate.set()
    await _until(lambda: len(world.turns) == 1)
    [state] = await world.workers.list_for(str(world.boss.id))
    assert state.state == "working"


async def test_a_workers_task_lost_to_a_restart_is_told_once_and_its_turn_closed() -> None:
    world = await _world()
    worker = await world.gems.create_worker(world.boss, "reader")
    await world.conversations.load(worker.id)
    record = world.conversations.recording(worker.id, "chat")
    # Opened by its boss, and never closed: the backend stopped in between.
    record.turn("boss", Cause(gem=str(world.boss.id), call_id="call_1", sent=3))
    await world.conversations.log.written()

    await world.workers.resume()
    await world.workers.resume()

    [event] = world.sink.events
    assert (event.name, event.data, event.worker, event.worker_turn) == (
        "worker.failed",
        LOST,
        str(worker.id),
        1,
    )
    closed = [e for e in await world.log(worker.id) if e["kind"] == "turn.closed"]
    assert [(e["turn"], e["outcome"], e["error"]) for e in closed] == [
        (1, "failed", "lost when the backend restarted")
    ]


async def test_a_gem_config_that_cannot_be_read_does_not_stop_the_app_starting() -> None:
    world = await _world()
    newer = {**world.docdb.collections["Gems"][0], "_id": ObjectId(), "version": 99}
    world.docdb.collections["Gems"].append(newer)

    # Logged and passed by: nobody is told, and nothing raises.
    await world.workers.resume()

    assert world.sink.events == []


async def test_a_gem_deleted_while_its_worker_is_made_keeps_no_live_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The delete comes in after the boss was checked, while its worker is looked for.
    world = await _world()
    named = world.gems.worker_named
    deleting: list[asyncio.Task[None]] = []

    async def worker_named(boss_id: str, name: str) -> GemConfig | None:
        deleting.append(asyncio.create_task(world.gems.delete(boss_id)))
        for _ in range(10):
            await asyncio.sleep(0)
        return await named(boss_id, name)

    monkeypatch.setattr(world.gems, "worker_named", worker_named)

    await world.send("reader")
    await asyncio.wait_for(deleting[0], 1)

    # Made before the delete, deleted with its boss, and its task cut before it ran: none
    # is left to run, or to be taken up after a restart.
    [made] = await world.gems.workers_of(str(world.boss.id), or_deleted=True)
    assert made.deleted_at is not None
    assert await world.gems.all_workers() == []
    await _until(lambda: len(world.sink.events) == 1)
    assert (world.sink.events[0].name, world.sink.events[0].data) == (
        "worker.failed",
        "It was deleted before it finished.",
    )
    assert world.turns == []


async def test_a_worker_is_offered_no_tools_for_workers() -> None:
    world = await _world()
    worker = await world.gems.create_worker(world.boss, "reader")

    assert [tool.name for tool in world.workers.tools_for(world.boss)] == [
        "send_worker",
        "stop_worker",
        "retire_worker",
        "workers",
        "worker_activity",
    ]
    assert world.workers.tools_for(worker) == []


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        ({"task": "x"}, "Name the worker"),
        ({"worker": "reader", "task": " "}, "Say what the task is"),
        ({"worker": "reader", "task": "x", "context": "squash"}, "`context` is one of"),
        ({"worker": "reader", "task": "x", "model": "Haiku 1"}, "`model` is one of: same, "),
        ({"worker": "x" * 101, "task": "x"}, "No worker can be called"),
    ],
)
async def test_a_task_that_cannot_be_sent_says_why(arguments: dict[str, str], said: str) -> None:
    world = await _world()

    result = await world.tools().run("send_worker", json.dumps(arguments), show=print)

    assert result.startswith(f"send_worker failed: {said}")
    assert world.turns == []
    assert await world.gems.workers_of(str(world.boss.id)) == []


async def test_a_gems_workers_are_listed_with_what_each_does() -> None:
    world = await _world()
    idle = await world.gems.create_worker(world.boss, "idle one")
    await world.send("reader", "Find the train times.")
    await _until(lambda: len(world.turns) == 1)

    listed = await world.workers.list_for(str(world.boss.id))

    assert [(s.worker.name, s.state, s.task, s.turns) for s in listed] == [
        ("reader", "working", "Find the train times.", 0),
        ("idle one", "idle", None, 0),
    ]
    assert listed[0].started_at is not None and listed[0].ended_at is None
    assert idle.boss == str(world.boss.id)


async def test_the_workers_tool_says_what_each_does_its_size_and_its_age() -> None:
    world = await _world()
    assert await world.tools().run("workers", "{}", show=print) == "You have no workers yet."
    await world.gems.create_worker(world.boss, "idle one")
    await world.send("reader", "Find the train times.\nThen the buses.")
    await _until(lambda: len(world.turns) == 1)
    reader = world.turns[0].task.worker
    # Its log was last written to three minutes ago.
    at = datetime.now(UTC) - timedelta(minutes=3, seconds=5)
    await world.store.write([LogEntry(gem_id=reader.id, kind="gem.reset", seq=0, at=at)])
    world.compactions.tokens = 12_400

    listed = await world.tools().run("workers", "{}", show=print)
    idle = await world.gems.worker_named(str(world.boss.id), "idle one")
    assert idle is not None

    assert listed.splitlines() == [
        f'- reader (id {reader.id}, Opus 5.5): working. Latest task: "Find the train '
        'times. …" Context: about 12,400 tokens. Last active 3 minutes ago.',
        f"- idle one (id {idle.id}, Opus 5.5): idle. No task yet. Context: about 12,400 "
        "tokens. Not active yet.",
    ]
    # Size and age only: never the cache or a cost.
    assert "cache" not in listed and "$" not in listed
    states = await world.workers.list_for(str(world.boss.id))
    assert [state.context_tokens for state in states] == [12_400, 12_400]


async def test_a_workers_size_that_cannot_be_worked_out_is_not_known() -> None:
    world = await _world()
    await world.gems.create_worker(world.boss, "reader")

    async def fails(gem_id: str) -> Any:
        raise RuntimeError("the store is out of reach")

    world.compactions.context = fails

    [state] = await world.workers.list_for(str(world.boss.id))
    assert state.context_tokens is None
    assert "Context: not known." in await world.tools().run("workers", "{}", show=print)


async def test_a_look_at_a_working_worker_says_how_far_it_has_got() -> None:
    world = await _world()
    await world.send("reader", "Find the train times.")
    await _until(lambda: len(world.turns) == 1)

    async def look() -> str:
        return await world.tools().run("worker_activity", '{"worker": "Reader"}', show=print)

    assert (await look()).splitlines() == [
        "reader is working on this task:",
        "Find the train times.",
        "It started just now.",
        "It has not begun yet.",
    ]
    calls = tuple(
        CallSeen("web_search", json.dumps({"query": f"train {n}"}), None) for n in range(11)
    )
    long = json.dumps({"query": "x" * 200})
    world.turns[0].seen = Progress(
        rounds=3,
        text="a" * 1_000 + "b" * 1_000,
        writing=True,
        calls=(*calls, CallSeen("web_search", long, 75.2)),
    )
    seen = (await look()).splitlines()

    assert seen[3:6] == [
        "Model rounds so far: 3.",
        "Now: running web_search for 1 minute.",
        "Its tool calls this task (the latest 10 of 12):",
    ]
    assert seen[6] == '- web_search {"query": "train 2"}'
    assert seen[15] == f"- web_search {long[:120]}…"
    assert seen[16:] == [
        "The end of its text so far (1,500 characters at most):",
        "…" + "a" * 500 + "b" * 1_000,
    ]

    world.turns[0].seen = Progress(rounds=1, text="", writing=False, calls=())
    assert (await look()).splitlines()[3:] == [
        "Model rounds so far: 1.",
        "Now: thinking.",
        "No tool calls yet.",
        "It has written nothing yet.",
    ]
    world.turns[0].seen = Progress(rounds=1, text="On it.", writing=True, calls=calls[:1])
    assert (await look()).splitlines()[4:] == [
        "Now: writing.",
        "Its tool calls this task:",
        '- web_search {"query": "train 0"}',
        "The end of its text so far (1,500 characters at most):",
        "On it.",
    ]
    # Looking steers nothing.
    assert not world.turns[0].stopped and world.sink.events == []


async def test_a_look_at_an_idle_worker_or_none_says_so() -> None:
    world = await _world()
    await world.gems.create_worker(world.boss, "reader")

    look = await world.tools().run("worker_activity", '{"worker": "reader"}', show=print)
    unknown = await world.tools().run("worker_activity", '{"worker": "writer"}', show=print)

    assert look == "reader is idle, and has had no task yet."
    assert unknown == "worker_activity failed: You have no worker called 'writer'"
    # A worker can be named by its id too, as `workers` lists it.
    reader = await world.gems.worker_named(str(world.boss.id), "reader")
    assert reader is not None
    by_id = await world.tools().run("worker_activity", f'{{"worker": "{reader.id}"}}', show=print)
    assert by_id == look


async def test_the_service_lists_a_gems_workers_and_hands_out_a_workers_boss() -> None:
    world = await _world()
    gems, boss = world.gems, world.boss
    service = GemsServiceV1Class(gems, world.conversations, workers=world.workers)
    worker = await gems.create_worker(boss, "reader")

    [listed] = await service.list_workers(str(boss.id))

    assert (listed.id, listed.name, listed.state, listed.turns) == (
        str(worker.id),
        "reader",
        "idle",
        0,
    )
    assert (listed.task, listed.started_at, listed.ended_at, listed.context_tokens) == (
        None,
        None,
        None,
        1_000,
    )
    assert (await service.get_gem(str(worker.id))).boss == str(boss.id)
    assert (await service.get_gem(str(boss.id))).boss is None
    assert [gem.id for gem in await service.list_gems()] == [str(boss.id)]
    with pytest.raises(NotFoundError):
        await service.list_workers(str(ObjectId()))


async def test_retire_refuses_foreign_workers_and_invalid_arguments() -> None:
    world = await _world()
    other = await world.gems.create(name="Other")
    foreign = await world.gems.create_worker(other, "reader")
    for name in (foreign.name, str(foreign.id)):
        result = await world.tools().run(
            "retire_worker", json.dumps({"worker": name, "reason": "Finished"}), show=print
        )
        assert "You have no worker called" in result
    own = await world.gems.create_worker(world.boss, "reader")
    for reason in ({}, {"reason": " "}, {"reason": 3}, {"reason": "Done", "extra": True}):
        result = await world.tools().run(
            "retire_worker", json.dumps({"worker": "reader", **reason}), show=print
        )
        assert "nonblank reason" in result
    assert (await world.gems.get(str(foreign.id))).deleted_at is None
    assert (await world.gems.get(str(own.id))).deleted_at is None


async def test_retire_refuses_a_name_that_is_another_workers_id() -> None:
    world = await _world()
    reader = await world.gems.create_worker(world.boss, "reader")
    other = await world.gems.create_worker(world.boss, str(reader.id))
    for text in (str(reader.id), str(reader.id).upper()):
        result = await world.tools().run(
            "retire_worker", json.dumps({"worker": text, "reason": "Finished"}), show=print
        )
        assert "matches two workers" in result
        assert await world.gems.exists(str(reader.id))
        assert await world.gems.exists(str(other.id))


async def test_retire_refuses_a_running_task_and_its_compaction() -> None:
    world = await _world()
    world.compactions.gate = gate = asyncio.Event()
    await world.send("reader", context="compact")
    await _until(lambda: len(world.compactions.asked) == 1)
    arguments = '{"worker":"reader","reason":"Finished"}'
    assert "is busy" in await world.tools().run("retire_worker", arguments, show=print)
    gate.set()
    await _until(lambda: len(world.turns) == 1)
    assert "is busy" in await world.tools().run("retire_worker", arguments, show=print)
    assert await world.stop("reader") == "Stopped reader. What it did so far stays with it."
    assert world.sink.events == []


@pytest.mark.parametrize("delete_boss", [False, True])
async def test_retirement_serializes_with_dispatch_and_boss_deletion(
    monkeypatch: pytest.MonkeyPatch, delete_boss: bool
) -> None:
    world = await _world()
    old = await world.gems.create_worker(world.boss, "reader")
    held, release = asyncio.Event(), asyncio.Event()
    mark = world.gems.delete_worker_locked

    async def retire_while_locked(worker: GemConfig) -> None:
        held.set()
        await release.wait()
        await mark(worker)

    monkeypatch.setattr(world.gems, "delete_worker_locked", retire_while_locked)
    async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
        retirement = tasks.create_task(
            world.tools().run(
                "retire_worker", '{"worker":"reader","reason":"Finished"}', show=print
            )
        )
        await held.wait()
        if delete_boss:
            competing = tasks.create_task(world.gems.delete(str(world.boss.id)))
        else:
            competing = tasks.create_task(world.send("reader"))
        await asyncio.sleep(0)
        assert not competing.done()
        release.set()
    assert retirement.result().startswith("Retired reader.")
    assert (await world.gems.get(str(old.id), or_deleted=True)).deleted_at is not None
    if delete_boss:
        assert await world.gems.deleted_with(str(world.boss.id)) == []
    else:
        [new] = await world.gems.workers_of(str(world.boss.id))
        assert new.id != old.id
        await world.stop("reader")
