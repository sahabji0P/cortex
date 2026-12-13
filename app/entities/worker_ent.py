"""
Workers: the gems a gem sends tasks to, and the running of each task.

A worker is a gem config with a boss: the id of the gem it works for (see `gem_ent.py`).
Everything a gem has works for it: its stored conversation, its log, its cache and cold
start, its compaction, its cost. It belongs to one boss, never talks to the user, has
no calls, no watches and no workers of its own, and keeps its context between tasks.

A gem that is not a worker has these tools for its workers (`tools_for`), in a call and
in writing:

- `send_worker` sends one a task. A name the gem has not used yet makes a new worker,
  with the worker instructions and the gem's model and built-in tools as they are then.
  A named model is saved before dispatch. `same` keeps an existing worker's model
  or copies the boss's for a new worker. Unknown or unavailable choices are refused.
  The task runs in the background, and the tool's result says so at once. `context`
  says whether the worker carries on from what it did before (`continue`), starts
  again, reset first (`fresh`), or carries on from a summary of it, compacted first
  (`compact`). Refused, as the tool's result, while that worker is still working, or
  while `MOST_WORKING` of the gem's workers are.
- `stop_worker` stops one: its task is cut where it is, as a new message cuts a reply,
  and its tool calls still running are stopped with it. Its boss is told by the tool's
  result, and by no event.
- `workers` lists them: each one's name, whether it works, its latest task (the first
  line), the estimated size of its context, and when it was last active. Never its
  cache or its cost.
- `worker_activity` looks at one, and never steers or wakes it. While it works: its
  task, since when, how many requests it has sent the model, what it does now (thinks,
  writes, or runs which tool for how long), its latest tool calls this task, and the
  end of its text so far, all from what its turn holds in memory (see `written_ent.py`).
  Idle: its latest task and the end of its last answer, from its log.

Before a task that is not `fresh`, a worker past `WORKER_COMPACT_OVER` estimated tokens
is compacted by itself (`auto`), as `compact` compacts it (`boss`), with the compaction
the user asks for (see `compaction_ent.py`). Nothing to compact, or a compaction that
fails, does not stop the task: it runs on the conversation as it is, and the failure is
in the worker's log (`compaction.ended`). A gem is never compacted by itself.

A task runs as a turn of the worker's own conversation, the way a reply an event wakes
runs: chat runs it (`run_tasks_with`, see `chat_ent.py`), streamed to every socket that
is open and stored even with none. The boss's log says it sent it (`worker.sent`), and
the worker's turn says the boss's call opened it (see `gem_log.py`).

When a task ends with an answer, its boss is told it as an event, through the sink every
watch hands its events to (see `events_ent.py`): `worker.done`, with the worker's last
message. A task that fails
is `worker.failed`, with why. A task its boss stopped, or that
its boss's reset stopped, is told by no event. One cut by anything else (the worker was
reset or deleted by the user) is `worker.failed`, with what cut it.

What runs is kept in memory. A task lost to a restart is told to its boss once, after
startup, as `worker.failed` (`resume`), and its turn is closed.

Whoever listens (the app's sockets) is told when one of a gem's workers is made,
starts a task, ends one, is compacted, reset, saved or deleted.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast

from bson import ObjectId
from pydantic import ValidationError

from app.core.errors import ConflictError, NotFoundError
from app.core.times import ago, lasted
from app.entities.compaction import WORKER_COMPACT_OVER, Compacted
from app.entities.conversation_ent import ConversationEntityClass, Settled, Stored
from app.entities.conversation_store import ConversationStoreClass, LogEntry
from app.entities.gem_ent import GemConfig, GemEntityClass, GemModelName, name_key
from app.entities.gem_event import EVENT_TEXT_LIMIT, EventSink, GemEvent
from app.entities.gem_log import CompactedBy
from app.entities.history import Added
from app.entities.model import MODELS, Item, ToolSpec
from app.entities.model_recovery import ModelFallback
from app.entities.tools import Tool
from app.entities.worker_roster import (
    RosterNote,
    known_workers,
    roster_note,
    worker_retired,
    worker_sent,
)
from app.entities.written_ent import Progress

__all__ = [
    "LOST",
    "MOST_WORKING",
    "CheckModel",
    "Compactions",
    "Context",
    "Listener",
    "RunTask",
    "Task",
    "Worked",
    "WorkerEntityClass",
    "WorkerState",
    "Working",
]

# How many of one gem's workers may be working at once. THE OWNER RULED ON 4.
MOST_WORKING = 4

# What a task lost to a restart is told to its boss with. The spec's words.
LOST = "lost when the backend restarted"
# What a task cut by anything but its boss is told with: the user reset the worker, or
# deleted it. THE OWNER HAS NOT RULED ON THIS WORDING.
_RESET = "It was reset before it finished."
_DELETED = "It was deleted before it finished."
# The result of a `send_worker` call made by a gem deleted while its reply ran on. THE
# OWNER HAS NOT RULED ON THIS WORDING.
_BOSS_DELETED = "No task was sent: you have been deleted."

# What a look at a worker shows at most: the end of its text, in characters, its latest
# tool calls, and the characters of each one's arguments.
_TAIL = 1_500
_CALLS = 10
_ARGUMENTS = 120

# Whether a worker carries on from what it did before, starts again, or carries on from a
# summary of it.
type Context = Literal["continue", "fresh", "compact"]
_CONTEXTS: tuple[Context, ...] = ("continue", "fresh", "compact")
# What `send_worker` takes as `model`: `_SAME_MODEL`, or the name of a model.
_SAME_MODEL = "same"
_MODELS: tuple[str, ...] = (_SAME_MODEL, *(info.name for info in MODELS))


def _providers() -> str:
    """Which provider each model is from, in the list's order.

    A model's name does not say it: asked to switch a worker to SubQ, a model has said
    that no SubQ model was offered while listing Savant 1.4 among them.
    """
    grouped: dict[str, list[str]] = {}
    for info in MODELS:
        grouped.setdefault(info.provider, []).append(info.name)
    said: list[str] = []
    for provider, names in grouped.items():
        joined = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
        said.append(f"{joined} {'is' if len(names) == 1 else 'are'} {provider}'s")
    return " The provider of each model: " + "; ".join(said) + "."


# Told the boss's id and the worker's of each worker made, started, ended, compacted,
# reset, saved or deleted. It may raise: that is not passed on.
type Listener = Callable[[str, str], Coroutine[Any, Any, None]]

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Task:
    """A task a gem sent one of its workers, as the worker's turn is to run it."""

    worker: GemConfig
    boss: GemConfig
    # As the boss wrote it.
    text: str
    # The `send_worker` call that sent it, in the boss's log.
    call_id: str
    context: Context
    # The user's, as the app last sent it to the boss: the line that gives the time is in it.
    time_zone: str | None
    # Writes the boss's `worker.sent` down, given the number of the task's turn in the
    # worker's log, and returns its number in the boss's log (None if it was not written).
    sent: Callable[[int | None], int | None]


@dataclass(frozen=True, slots=True)
class Worked:
    """How a worker's task ended.

    `done`: it answered, and `text` is its answer, its last message. `cut`: it was cut
    off (stopped, reset or deleted). `failed`: `text` says why. `turn` is the number of
    its turn in the worker's log, None if none was opened.
    """

    outcome: Literal["done", "cut", "failed"]
    text: str
    turn: int | None
    recovery: tuple[ModelFallback, ...] = ()


class Working(Protocol):
    """A worker's task while it runs: a turn of the worker's conversation."""

    # Set once the task's turn is stored and its last frame sent, and `worked` says how
    # it ended.
    over: asyncio.Event

    @property
    def worked(self) -> Worked | None: ...

    def stop(self) -> None:
        """Cut the task where it is, and stop its tool calls still running."""
        ...

    def progress(self) -> Progress | None:
        """How far the task has got, once its reply has begun. Looking changes nothing."""
        ...


# Runs a task as a turn of the worker's conversation. Returns at once.
type RunTask = Callable[[Task], Working]
# Why no reply can be made with a model (its provider has no key), or None if one can.
type CheckModel = Callable[[GemModelName], str | None]


class Measured(Protocol):
    """Where a gem's context stands. Only its estimated size is read here."""

    @property
    def tokens(self) -> int: ...


class Compactions(Protocol):
    """What compacts a worker and measures its context (see `compaction_ent.py`)."""

    async def compact(self, gem_id: str, *, by: CompactedBy = "user") -> Compacted: ...

    async def context(self, gem_id: str) -> Measured: ...


@dataclass(slots=True)
class _Running:
    """One of a gem's workers while it works, from `send_worker` until its task is over."""

    boss: str
    task: str
    started_at: datetime
    # The latest entry of its boss's log when it was sent: its boss reset after it is
    # not told its answer. None if the boss's log was not open.
    since: int | None
    # Its turn, once it has begun.
    turn: Working | None = None
    # Whether it is being compacted before its task, which then waits.
    compacting: bool = False
    # Its boss stopped it, or was reset: nobody is told.
    stopped: bool = False
    # Why something else cut it, if it said: its boss is told.
    why: str | None = None
    over: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(frozen=True, slots=True)
class WorkerState:
    """One of a gem's workers, as the app lists it."""

    worker: GemConfig
    state: Literal["idle", "compacting", "working"]
    # Its latest task, as its boss wrote it, and when it started and ended (None while
    # it works). None for a worker that has had no task.
    task: str | None
    started_at: datetime | None
    ended_at: datetime | None
    # When its log last had anything written.
    last_active_at: datetime | None
    # How many tasks it has had since it was last reset.
    turns: int
    # The estimated size of its context, as `GET /context` gives it. None if not known.
    context_tokens: int | None


_SEND_WORKER = ToolSpec(
    name="send_worker",
    description=(
        "Send one of your workers a task, to do in the background. A worker is a helper of "
        "yours with your tools, and it keeps what it has done between tasks. A new name "
        "makes a new worker. This returns at once: the worker's answer comes back to you "
        "as an event when it is done."
    ),
    parameters={
        "type": "object",
        "properties": {
            "worker": {
                "type": "string",
                "description": "The worker's name: a short name you choose. A new one makes it.",
            },
            "task": {
                "type": "string",
                "description": (
                    "The task, in plain words, with everything the worker needs: it knows "
                    "only what you tell it and what it did before."
                ),
            },
            "context": {
                "type": "string",
                "enum": list(_CONTEXTS),
                "description": (
                    "continue: the worker keeps what it did before. fresh: it starts again, "
                    "knowing nothing from before. compact: it keeps a summary of what it did "
                    "before, in place of all of it."
                ),
            },
            "model": {
                "type": "string",
                "enum": list(_MODELS),
                "description": (
                    "same keeps an existing worker's model or copies yours for a new worker. "
                    "Name a model to switch that worker now and for future tasks. Use continue "
                    "to keep its history, which the new provider will receive. Tell the user "
                    "when you change a worker's configured model and why." + _providers()
                ),
            },
        },
        "required": ["worker", "task", "context", "model"],
        "additionalProperties": False,
    },
)

_WORKERS = ToolSpec(
    name="workers",
    description=(
        "List all your workers, one line each: its name, id and model, whether it is working, its "
        "latest task, how much it holds (its context, in tokens), and when it was last "
        "active. To see what one worker is doing right now, use worker_activity instead."
    ),
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
)

_WORKER_ACTIVITY = ToolSpec(
    name="worker_activity",
    description=(
        "Look at what one worker is doing right now, or did last, by its name or id: its "
        "task, how far it has got, its tool calls, and the end of what it wrote. Use this "
        "when you want to know what a worker is doing. Looking does not disturb it."
    ),
    parameters={
        "type": "object",
        "properties": {
            "worker": {"type": "string", "description": "The worker's name, or its id."}
        },
        "required": ["worker"],
        "additionalProperties": False,
    },
)

_STOP_WORKER = ToolSpec(
    name="stop_worker",
    description=(
        "Stop one of your workers: its task is cut where it is, and nothing comes back from "
        "it. What it did so far stays with it."
    ),
    parameters={
        "type": "object",
        "properties": {
            "worker": {"type": "string", "description": "The worker's name, or its id."}
        },
        "required": ["worker"],
        "additionalProperties": False,
    },
)


_RETIRE_WORKER = ToolSpec(
    name="retire_worker",
    description=(
        "Retire one of your idle workers. Its history is kept for the user and its name "
        "is free for a new worker. Retirement cannot be undone."
    ),
    parameters={
        "type": "object",
        "properties": {
            "worker": {"type": "string", "description": "Your worker's name or id."},
            "reason": {"type": "string", "description": "Why you are retiring the worker."},
        },
        "required": ["worker", "reason"],
        "additionalProperties": False,
    },
)


class WorkerEntityClass:
    """Send gems' workers their tasks, stop them, and tell each boss what came of them."""

    def __init__(
        self,
        *,
        gems: GemEntityClass,
        conversations: ConversationEntityClass,
        store: ConversationStoreClass,
        sink: EventSink,
    ) -> None:
        self._gems = gems
        self._conversations = conversations
        self._store = store
        # Where a worker's answer is handed, as a watch's events are.
        self._sink = sink
        # What runs a task: chat, once it is made (`run_tasks_with`).
        self._run: RunTask | None = None
        # Why a model cannot be used, once chat is made (`check_models_with`).
        self._unusable: CheckModel | None = None
        # What compacts a worker before a task, once it is made (`compact_with`).
        self._compactions: Compactions | None = None
        # Each worker that works now, by its id.
        self._working: dict[str, _Running] = {}
        self._listeners: set[Listener] = set()
        # Running a task, and telling listeners, run on their own.
        self._chores: set[asyncio.Task[None]] = set()
        gems.when_deleted(self._deleted)
        gems.when_worker_changed(self._tell)
        conversations.when_reset(self._reset)
        conversations.when_settled(self._settled)

    def run_tasks_with(self, run: RunTask) -> None:
        """What runs a worker's task: chat, which writes a turn of its conversation."""
        self._run = run

    def check_models_with(self, unusable: CheckModel) -> None:
        """What says why a worker cannot use a model: chat, which has the keys."""
        self._unusable = unusable

    def compact_with(self, compactions: Compactions) -> None:
        """What compacts a worker before a task, and measures it: the compactions."""
        self._compactions = compactions

    def listen(self, listener: Listener) -> None:
        """Tell `listener` of each change to a gem's workers, until `ignore`."""
        self._listeners.add(listener)

    def ignore(self, listener: Listener) -> None:
        self._listeners.discard(listener)

    def tools_for(self, gem: GemConfig) -> list[Tool]:
        """The gem's tools for its workers: to send, stop and list them. A worker has none.

        Bad arguments raise, with words the gem can act on. A refusal is the result.
        """
        if gem.boss is not None:
            return []

        async def send_worker(arguments: str, call_id: str) -> str:
            return await self._send(gem, _arguments(arguments), call_id)

        async def send_unnamed(arguments: str) -> str:
            return await send_worker(arguments, "")

        async def stop_worker(arguments: str) -> str:
            return await self._stop(gem, _arguments(arguments))

        async def retire_worker(arguments: str) -> str:
            return await self._retire(gem, _arguments(arguments))

        async def workers(arguments: str) -> str:
            return _listed(await self.list_for(str(gem.id)))

        async def worker_activity(arguments: str) -> str:
            return await self._activity(gem, _arguments(arguments))

        return [
            Tool(
                _SEND_WORKER,
                send_unnamed,
                shown=lambda arguments: f"Sending {_named(arguments)} a task",
                run_called=send_worker,
            ),
            Tool(
                _STOP_WORKER, stop_worker, shown=lambda arguments: f"Stopping {_named(arguments)}"
            ),
            Tool(
                _RETIRE_WORKER,
                retire_worker,
                shown=lambda arguments: f"Retiring {_named(arguments)}",
            ),
            Tool(_WORKERS, workers, shown=lambda arguments: "Looking at its workers"),
            Tool(
                _WORKER_ACTIVITY,
                worker_activity,
                shown=lambda arguments: f"Looking at {_named(arguments)}",
            ),
        ]

    def roster_for(self, boss: ObjectId, stored: Stored) -> RosterNote:
        """Read live worker configs when the boss is about to make a request."""
        compacted = stored.compacted
        # The sent view preserves event items. A user message that looks like an
        # event cannot establish what the backend delivered. Keep the original
        # objects alive so their identities cannot be reused.
        events = {
            id(entry.item): entry.item
            for entry in stored.entries
            if isinstance(entry.delivers, int)
        }
        summarized = compacted is not None and bool(
            known_workers(
                [
                    entry.item
                    for entry in stored.entries
                    if entry.seq is not None and entry.seq < compacted.through
                ],
                events.keys(),
            )[0]
        )

        async def note(history: Sequence[Item], added: Sequence[Added]) -> Added | None:
            current = {
                worker.name: worker.model for worker in await self._gems.workers_of(str(boss))
            }
            return roster_note(
                current,
                history,
                events.keys() | {id(one.item) for one in added if one.source == "event"},
                after_compaction=compacted is not None,
                summarized_workers=summarized,
            )

        return note

    async def list_for(self, boss_id: str, *, deleted: bool = False) -> list[WorkerState]:
        """The gem's workers, the newest first, each as it stands now.

        Those not deleted, or for a `deleted` gem, those deleted with it.
        """
        workers = await (
            self._gems.deleted_with(boss_id) if deleted else self._gems.workers_of(boss_id)
        )
        return [await self._state(worker) for worker in workers]

    async def resume(self) -> None:
        """Tell each boss of a task lost to a restart, once, and close its turn.

        Called once, when the app starts. A task runs in this process's memory, so one
        whose turn was opened by its boss and never closed was lost. If the workers
        cannot be read, the app starts all the same, and nobody is told.
        """
        try:
            workers = await self._gems.all_workers()
        except Exception:
            _log.warning("the workers could not be read: no lost task is told", exc_info=True)
            return
        for worker in workers:
            try:
                await self._lost(worker)
            except Exception:
                _log.warning("worker %s: a lost task could not be told", worker.id, exc_info=True)

    async def _send(self, boss: GemConfig, given: dict[str, Any], call_id: str) -> str:
        """Send the task a `send_worker` call asks for, and say so, or why not."""
        name, text = given.get("worker"), given.get("task")
        context = given.get("context") or "continue"
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Name the worker, in `worker`")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Say what the task is, in `task`")
        if context not in _CONTEXTS:
            raise ValueError(f"`context` is one of: {', '.join(_CONTEXTS)}")
        asked = given.get("model") or _SAME_MODEL
        if asked not in _MODELS:
            raise ValueError(f"`model` is one of: {', '.join(_MODELS)}")
        model = None if asked == _SAME_MODEL else cast("GemModelName", asked)
        if self._run is None:
            raise RuntimeError("no task can be run here")
        key = str(boss.id)
        # The boss's lock, which its delete holds too: a worker is made and its task
        # started for a boss that is still a gem, and then its delete finds the worker.
        async with self._gems.lock(key):
            if not await self._gems.is_gem(key):
                # A reply that runs on after its gem was deleted makes no worker.
                return _BOSS_DELETED
            worker = await self._gems.worker_named(key, name)
            if worker is not None and str(worker.id) in self._working:
                return (
                    f"{worker.name} is still working on its last task: stop it, or wait for "
                    "its answer"
                )
            if sum(running.boss == key for running in self._working.values()) >= MOST_WORKING:
                return (
                    f"You have {MOST_WORKING} workers working already: wait for an answer, "
                    "or stop one"
                )
            made = worker is None
            switched = ""
            why = None if model is None or self._unusable is None else self._unusable(model)
            if why is not None:
                if worker is not None:
                    return f"{why}: choose another model. {worker.name} is unchanged."
                return f"{why}: name another model, or `{_SAME_MODEL}` for yours"
            if worker is None:
                try:
                    worker = await self._gems.create_worker(boss, name, model=model)
                except (ValidationError, ConflictError) as err:
                    raise ValueError(f"No worker can be called {name.strip()!r}") from err
            elif model is not None and model != worker.model:
                previous = worker.model or "the default model"
                worker = await self._gems.update(str(worker.id), {"model": model})
                switched = f" Switched from {previous} to {model}."
            since = self._conversations.log.latest(boss.id)
            running = self._working[str(worker.id)] = _Running(key, text, datetime.now(UTC), since)
        if made:
            self._tell(key, str(worker.id))
        task = Task(
            worker=worker,
            boss=boss,
            text=text,
            call_id=call_id,
            context=context,
            time_zone=self._conversations.time_zone(key),
            sent=lambda turn: self._sent(boss, worker, text, call_id, context, turn),
        )
        self._chore(self._work(running, task))
        return (
            f"Sent to {worker.name}.{switched} Its answer comes back to you as an event."
            + worker_sent(worker.name, worker.model)
        )

    def _sent(
        self,
        boss: GemConfig,
        worker: GemConfig,
        text: str,
        call_id: str,
        context: str,
        turn: int | None,
    ) -> int | None:
        """Write down in the boss's log that it sent its worker this task."""
        return self._conversations.log.note(
            boss.id,
            "worker.sent",
            None,
            {
                "worker": str(worker.id),
                "name": worker.name,
                "call_id": call_id,
                "context": context,
                "task": text,
                "worker_turn": turn,
            },
        )

    async def _work(self, running: _Running, task: Task) -> None:
        """Run a task, then tell its boss what came of it."""
        key = str(task.worker.id)
        self._tell(running.boss, key)
        worked: Worked
        try:
            # The boss's log is written to when the task's turn opens.
            await self._conversations.log.open(task.boss.id)
            if task.context == "fresh":
                await self._conversations.reset(key)
            elif not running.stopped and running.why is None:
                await self._compact_first(running, key, task.context)
            if running.stopped or running.why is not None or self._run is None:
                worked = Worked("cut", "", None)
            else:
                running.turn = self._run(task)
                await running.turn.over.wait()
                worked = running.turn.worked or Worked("failed", "it ended unsaid", None)
        except Exception as exc:
            worked = Worked("failed", f"the task could not be run: {exc}", None)
        finally:
            if self._working.get(key) is running:
                del self._working[key]
            running.over.set()
            self._tell(running.boss, key)
        await self._answer(running, task, worked)

    async def _compact_first(self, running: _Running, key: str, context: Context) -> None:
        """Compact the worker before its task: its boss asked, or it is past the line.

        The task runs all the same when it is not: with nothing to compact, or when
        compacting failed, which its log says (`compaction.ended`). A context that cannot
        be measured is not compacted.
        """
        if self._compactions is None:
            return
        by: CompactedBy = "boss"
        if context != "compact":
            tokens = await self._tokens(key)
            if tokens is None or tokens <= WORKER_COMPACT_OVER:
                return
            by = "auto"
        running.compacting = True
        self._tell(running.boss, key)
        try:
            await self._compactions.compact(key, by=by)
        except ConflictError:
            pass  # nothing new to compact
        except Exception:
            _log.warning("worker %s: not compacted, its task runs all the same", key, exc_info=True)
        finally:
            running.compacting = False

    async def _answer(self, running: _Running, task: Task, worked: Worked) -> None:
        """Tell the boss its worker's answer, or why it has none. A task stopped by its
        boss, or by its boss's reset, is told by no event: even one that was stopped
        when its answer was already written, while it was stored."""
        if running.stopped:
            return
        if worked.outcome == "done":
            name, data = "worker.done", worked.text
        elif worked.outcome == "failed":
            name, data = "worker.failed", worked.text
        else:
            name, data = "worker.failed", running.why or _RESET
        if worked.recovery:
            attempts = "\n".join(fallback.describe() for fallback in worked.recovery)
            data = (
                "Automatic model fallback for this task. The worker's configured model "
                "is unchanged by fallback. Tell the user about the fallback and task outcome.\n"
                f"{attempts}\n\nTask outcome: {data}"
            )
        await self._tell_boss(
            task.boss.id,
            task.worker,
            name,
            data,
            worked.turn,
            running.since,
        )

    async def _tell_boss(
        self,
        boss_id: ObjectId,
        worker: GemConfig,
        name: str,
        data: str,
        turn: int | None,
        since: int | None = None,
    ) -> None:
        """Hand the boss an event of its worker's. A boss that is gone is told nothing, nor
        one reset since entry `since` of its log (see `GemEvent.since`)."""
        event = GemEvent(
            gem_id=boss_id,
            watch_id=None,
            source="worker",
            name=name,
            about=worker.name,
            data=_cut(data),
            at=datetime.now(UTC),
            # Its own, so that one handed over again is kept once.
            event_id=None if turn is None else f"worker:{worker.id}:{turn}",
            worker=str(worker.id),
            worker_turn=turn,
            since=since,
        )
        try:
            await self._sink.arrived(event)
        except NotFoundError:
            return  # the boss was deleted, and its workers with it

    async def _stop(self, boss: GemConfig, given: dict[str, Any]) -> str:
        """Stop the worker a `stop_worker` call names, and say so once it has stopped."""
        worker = await self._named(boss, given)
        running = self._working.get(str(worker.id))
        if running is None:
            return f"{worker.name} is not working on anything."
        _cut_off(running)
        await running.over.wait()
        return f"Stopped {worker.name}. What it did so far stays with it."

    async def _retire(self, boss: GemConfig, given: dict[str, Any]) -> str:
        reason = given.get("reason")
        if set(given) != {"worker", "reason"} or not isinstance(reason, str) or not reason.strip():
            raise ValueError("Give only a worker name or id and a nonblank reason")
        key = str(boss.id)
        async with self._gems.lock(key):
            if not await self._gems.is_gem(key):
                return "No worker was retired: you have been deleted."
            worker = await self._named(boss, given)
            worker_key = str(worker.id)
            kept = self._conversations.find(worker_key)
            if worker_key in self._working or (kept is not None and kept.writer is not None):
                return f"{worker.name} is busy. Wait until it is idle before retiring it."
            await self._gems.delete_worker_locked(worker)
        return f"Retired {worker.name}. Its history is kept for the user." + worker_retired(
            worker.name
        )

    async def _named(self, boss: GemConfig, given: dict[str, Any]) -> GemConfig:
        """The worker a call names, among the boss's. Raises, with words the gem can act on."""
        name = given.get("worker")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Name the worker, in `worker`")
        key = name_key(name)
        matches = [
            worker
            for worker in await self._gems.workers_of(str(boss.id))
            if key in (name_key(worker.name), str(worker.id))
        ]
        if not matches:
            raise ValueError(f"You have no worker called {name.strip()!r}")
        if len(matches) > 1:
            raise ValueError("That matches two workers. Use a unique name or id from workers().")
        return matches[0]

    async def _activity(self, boss: GemConfig, given: dict[str, Any]) -> str:
        """What the worker a `worker_activity` call names is doing, or did last.

        Read from memory while it works, and from its log when it is idle: nothing is
        written, and the worker is neither woken nor held.
        """
        worker = await self._named(boss, given)
        running = self._working.get(str(worker.id))
        if running is not None:
            progress = None if running.turn is None else running.turn.progress()
            return _at_work(worker.name, running, progress)
        await self._conversations.log.written(worker.id)
        tasks = await self._tasks(worker.id)
        if not tasks or tasks[-1].turn is None:
            return f"{worker.name} is idle, and has had no task yet."
        turn = tasks[-1].turn
        said = await self._brief(worker.id, tasks)
        answer = await self._store.of_turn(worker.id, turn, "gem.said", last=True)
        lines = [f"{worker.name} is idle.", "Its latest task:", _content(said) or "(not kept)"]
        text = _content(answer)
        if text:
            lines += [f"The end of its last answer ({_TAIL:,} characters at most):", _tail(text)]
        else:
            lines.append("It gave no answer.")
        return "\n".join(lines)

    async def _brief(self, worker_id: ObjectId, tasks: list[LogEntry]) -> LogEntry | None:
        """Find the worker turn linked to the latest task dispatch."""
        latest = tasks[-1]
        if latest.turn is None:
            return None
        said = await self._store.of_turn(worker_id, latest.turn, "user.said")
        if said is None and len(tasks) > 1:
            previous = tasks[-2]
            call = latest.data.get("cause", {}).get("call_id")
            if (
                call
                and previous.turn is not None
                and previous.data.get("cause", {}).get("call_id") == call
            ):
                return await self._store.of_turn(worker_id, previous.turn, "user.said")
        return said

    async def _tasks(self, worker_id: ObjectId) -> list[LogEntry]:
        """The `turn.opened` of each of the worker's tasks, oldest first."""
        return [
            entry
            for entry in await self._store.of_kind(worker_id, "turn.opened")
            if entry.data.get("by") == "boss"
        ]

    async def _state(self, worker: GemConfig) -> WorkerState:
        """A worker as it stands now: in memory while it works, and from its log."""
        running = self._working.get(str(worker.id))
        await self._conversations.log.written(worker.id)
        opened = await self._tasks(worker.id)
        reset = await self._store.last(worker.id, "gem.reset")
        turns = sum(reset is None or entry.seq > reset.seq for entry in opened)
        last = await self._store.last(worker.id)
        task = started_at = ended_at = None
        if opened and (latest := opened[-1]).turn is not None:
            said = await self._brief(worker.id, opened)
            task = None if said is None else _content(said)
            started_at = latest.at
            closed = await self._store.of_turn(worker.id, latest.turn, "turn.closed")
            ended_at = None if closed is None else closed.at
        if running is not None:
            # Its task may not have opened its turn yet, as while it is reset first.
            task, started_at, ended_at = running.task, running.started_at, None
        return WorkerState(
            worker=worker,
            state="idle" if running is None else "compacting" if running.compacting else "working",
            task=task,
            started_at=started_at,
            ended_at=ended_at,
            last_active_at=None if last is None else last.at,
            turns=turns,
            context_tokens=await self._tokens(str(worker.id)),
        )

    async def _tokens(self, key: str) -> int | None:
        """The estimated size of the worker's context, or None if it cannot be worked out."""
        if self._compactions is None:
            return None
        try:
            return (await self._compactions.context(key)).tokens
        except Exception:
            _log.warning("worker %s: its context could not be measured", key, exc_info=True)
            return None

    async def _lost(self, worker: GemConfig) -> None:
        """Tell the boss of the worker's task lost to a restart, if it has one, and close it.

        The boss is told first: one told and not closed is kept once by its own id, if
        the backend stops in between and this runs again.
        """
        opened = await self._store.last(worker.id, "turn.opened")
        if opened is None or opened.data.get("by") != "boss" or opened.turn is None:
            return
        if await self._store.of_turn(worker.id, opened.turn, "turn.closed") is not None:
            return
        if worker.boss is not None:
            await self._tell_boss(ObjectId(worker.boss), worker, "worker.failed", LOST, opened.turn)
        log = self._conversations.log
        await log.open(worker.id)
        log.note(worker.id, "turn.closed", opened.turn, {"outcome": "failed", "error": LOST})
        await log.written(worker.id)

    async def _reset(self, gem_id: ObjectId) -> None:
        """A gem was reset: its workers that work are stopped, and kept. Nobody is told."""
        for running in self._working.values():
            if running.boss == str(gem_id):
                _cut_off(running)

    def _deleted(self, gem_id: ObjectId) -> None:
        """A gem was deleted: if it is a worker that works, it is stopped, and its boss told."""
        running = self._working.get(str(gem_id))
        if running is not None:
            _cut_off(running, _DELETED)

    def _settled(self, key: str, after: Settled) -> None:
        """A gem was compacted or reset: if it is a worker, whoever listens is told."""
        if after in ("reset", "compaction"):
            self._chore(self._tell_if_worker(key))

    async def _tell_if_worker(self, key: str) -> None:
        with contextlib.suppress(NotFoundError, ValidationError):
            gem = await self._gems.get(key)
            if gem.boss is not None:
                self._tell(gem.boss, key)

    def _tell(self, boss: str, worker: str) -> None:
        """Tell every listener that one of the boss's workers changed, without waiting."""
        for listener in list(self._listeners):
            self._chore(_quietly(listener, boss, worker))

    def _chore(self, work: Coroutine[Any, Any, None]) -> None:
        chore = asyncio.create_task(work)
        self._chores.add(chore)
        chore.add_done_callback(_done)
        chore.add_done_callback(self._chores.discard)


def _cut_off(running: _Running, why: str | None = None) -> None:
    """Cut a worker's task off. With no `why`, its boss stopped it and is not told."""
    if why is None:
        running.stopped = True
    elif not running.stopped:
        running.why = why
    if running.turn is not None:
        running.turn.stop()


def _listed(states: list[WorkerState]) -> str:
    """A gem's workers, as the gem reads them."""
    if not states:
        return "You have no workers yet."
    lines: list[str] = []
    for state in states:
        task = "No task yet." if state.task is None else f'Latest task: "{_first_line(state.task)}"'
        size = (
            "Context: not known."
            if state.context_tokens is None
            else f"Context: about {state.context_tokens:,} tokens."
        )
        active = (
            "Not active yet."
            if state.last_active_at is None
            else f"Last active {ago(state.last_active_at)}."
        )
        model = "" if state.worker.model is None else f", {state.worker.model}"
        lines.append(
            f"- {state.worker.name} (id {state.worker.id}{model}): {state.state}. "
            f"{task} {size} {active}"
        )
    return "\n".join(lines)


def _at_work(name: str, running: _Running, progress: Progress | None) -> str:
    """What a worker at work is doing, as its boss reads it."""
    lines = [
        f"{name} is working on this task:",
        running.task,
        f"It started {ago(running.started_at)}.",
    ]
    if progress is None or progress.rounds == 0:
        lines.append("It has not begun yet.")
        return "\n".join(lines)
    lines.append(f"Model rounds so far: {progress.rounds}.")
    running_calls = [call for call in progress.calls if call.running is not None]
    if running_calls:
        now = ", and ".join(
            f"running {call.name} for {lasted(call.running or 0)}" for call in running_calls
        )
    else:
        now = "writing" if progress.writing else "thinking"
    lines.append(f"Now: {now}.")
    if progress.calls:
        shown = progress.calls[-_CALLS:]
        more = len(progress.calls) > len(shown)
        lines.append(
            f"Its tool calls this task (the latest {len(shown)} of {len(progress.calls)}):"
            if more
            else "Its tool calls this task:"
        )
        lines += [f"- {call.name} {_short(call.arguments)}" for call in shown]
    else:
        lines.append("No tool calls yet.")
    if progress.text:
        lines += [
            f"The end of its text so far ({_TAIL:,} characters at most):",
            _tail(progress.text),
        ]
    else:
        lines.append("It has written nothing yet.")
    return "\n".join(lines)


def _content(entry: LogEntry | None) -> str:
    """The text of a message the worker remembers, or "" if there is none."""
    return "" if entry is None else str(entry.data["item"].get("content", ""))


def _tail(text: str) -> str:
    """The end of a text, `_TAIL` characters at most, marked where it was cut."""
    return text if len(text) <= _TAIL else f"…{text[-_TAIL:]}"


def _short(arguments: str) -> str:
    """A tool call's arguments, on one line, cut short."""
    flat = " ".join(arguments.split())
    return flat if len(flat) <= _ARGUMENTS else f"{flat[:_ARGUMENTS]}…"


def _first_line(text: str) -> str:
    """The first line of a task, marked when there is more."""
    lines = text.strip().splitlines() or [""]
    return lines[0].strip() + (" …" if len(lines) > 1 else "")


def _arguments(text: str) -> dict[str, Any]:
    given = json.loads(text) if text.strip() else {}
    if not isinstance(given, dict):
        raise ValueError("the arguments are not an object")
    return cast("dict[str, Any]", given)


def _named(arguments: str) -> str:
    """The worker a call names, for what its `chat.tool` frame says."""
    name = _arguments(arguments).get("worker")
    return name.strip() if isinstance(name, str) and name.strip() else "a worker"


def _cut(text: str) -> str:
    """A worker's answer, cut to `EVENT_TEXT_LIMIT` with a line saying so if it is longer."""
    if len(text) <= EVENT_TEXT_LIMIT:
        return text
    note = f"\n[The answer was {len(text)} characters long. Only the first part is shown.]"
    return f"{text[: EVENT_TEXT_LIMIT - len(note)]}{note}"


async def _quietly(listener: Listener, boss: str, worker: str) -> None:
    """Tell a listener: one that has gone, or fails, is not a fault."""
    with contextlib.suppress(Exception):
        await listener(boss, worker)


def _done(chore: asyncio.Task[None]) -> None:
    """A chore has ended. One that failed is said: a boss may not have been told."""
    if not chore.cancelled() and (failure := chore.exception()) is not None:
        _log.warning("a worker's task could not be ended", exc_info=failure)
