"""
Gem log entity: everything of a gem, written down as it happens, in one list.

This is where every entry gets its number, and the one place entries are written from.
Each thing is written once, as the kind of entry it is, at the moment it is final. Every
kind and its fields are in docs/chat-contract.md ("A gem's log"). The kinds a gem
remembers (`conversation_store.REMEMBERED`) are handed over the moment they join the
history (`Recording.remember`), so the log's order is the order the model was sent
things in.

The other kinds are what happened. No model is ever sent them. Each belongs to a turn
unless it says otherwise:

- `call.opened`, `call.closed`   a call began, or ended. No turn. Writing has neither.
- `gem.reset`        the user reset the gem. No turn. The gem knows nothing from
                     before it: its conversation starts again after it. Unlike the
                     rest, it cannot be lost: a reset is done only once it is stored
                     (`record_reset`).
- `event.came`       an event came in, for a watch of the gem's (see `gem_event.py`),
                     with all that is known of it. No turn. Like a reset, it cannot be
                     lost: it is written at once, and the source that brought it is told
                     only once it is stored (`record_event`). The gem is told it later,
                     by an `event.received` that `delivers` it.
- `watch.added`, `watch.removed`  the gem made a watch, or it was removed (`by` the
                     `gem` or the `user`). No turn. Written by `watch_ent.py`.
- `turn.opened`      a reply was asked for. `by` says by what: the `user`, the `gem`
                     speaking first, a `background_result` that is to be told, an
                     `event` that came in, or for a worker its `boss`, which sent it a
                     task. `mode` is `call` or `chat`. A turn that tells results or
                     events, and a worker's task, says which in `cause` (see `Cause`).
                     An older log also has `compaction`: a compaction was once a turn
                     of its own.
- `worker.sent`      the gem sent one of its workers a task (see `worker_ent.py`):
                     the `worker`'s id, its `name`, the `call_id` of the `send_worker`
                     call, the `context` asked for, the `task`, and `worker_turn`, the
                     number of the task's turn in the worker's log. No turn.
- `compaction.started`  a compaction began (see `compaction.py`), asked for `by` the
                     `user`, a worker's `boss`, or `auto` (a worker past its line). No
                     turn: a compaction is no reply, and takes no turn number. Its
                     number is the compaction's id, which its other entries name
                     (`compaction`): its request's `request.sent` and `request.done`,
                     which belong to no turn, its `context.compacted`, and
                     `compaction.ended`. An older one has no `by`: the user asked.
- `settings.changed` the model, the instructions or the tools differ from what was
                     last written down. Only the parts that changed, each in full.
                     Written when a conversation says what its requests are made
                     with, before its turn and anything it remembers, in no turn. A
                     change found later (the way to the provider) is written just
                     before the request it applies to, in that request's turn.
- `cache.cold`       the conversation starts cold (see `cold_start.py`): `reason` is
                     `settings`, `compaction` or `quiet`, and `before` the number of the
                     last request sent. From here on, long tool results before `before` are sent
                     expired. Written after `settings.changed`, in no turn. Like what
                     the gem remembers, it must be stored: what is sent depends on it.
- `request.sent`     a request went to the model. It was sent everything the gem
                     remembered by then: every remembered entry before this one since
                     the last reset, and nothing else, as the latest `cache.cold` and
                     `context.compacted` before it have them sent (the second puts its
                     summary, a line of ours, in place of what came before its line). A
                     compaction's request is sent one more line of ours after them: the
                     one that marks where the conversation ends. `count` is how many
                     items that is. A request belongs to a turn, or names its compaction.
- `request.done`     how the request ended: `done`, `failed`, or `cut` while the model
                     was still producing. Everything the model produced, in full: its
                     text, its tool calls, and its reasoning as readable text (None
                     when it gave none). When the first of it came, the tokens
                     charged for and their cost.
- `tool.started`     a tool call began to run. Its arguments are in the `request.done`
                     of the request that made it.
- `tool.backgrounded`  its reply was over while it still ran: it carries on in the
                     background, and the gem was given a placeholder as its result.
- `search.ran`       one try of a web search call ended: the `service` that ran it
                     (`openai` or `parallel`), the `model` that ran OpenAI's, its
                     `attempt` (a try after the first ran because the one before
                     failed), `outcome` (`done`, `failed` or `cancelled`), `error`,
                     `seconds`, and how many `sources` it gave the gem. What it was
                     charged for, if it is done: OpenAI's tokens (`usage`), how many
                     searches (`calls`), and the cost; and `via`, the way OpenAI's
                     request went. Written as the try ends, before its call's
                     `tool.done`.
- `tool.done`        it ended: `done`, `failed` or `cancelled`, and how many `seconds`
                     it ran. `background` says whether it ended in the background, and
                     only then is its `result` here: nothing remembers it yet. It
                     reaches the gem later, as a stub call and a result that name it
                     (`delivers`). The result of a call that ended within its reply is
                     in the `tool.result` that remembers it, and nowhere else.

Every entry of a tool call names the turn that made the call, whenever it is written,
and the call by its `call_id`. So a call that went on in the background reads, in the
order of time: started, backgrounded, done, and then delivered, or cancelled, or closed
as lost after a restart (a stub whose `source` is `lost-call`). A web search's tries
fall between its start and its end, each where it ended.

- `context.compacted`  the conversation was compacted (see `compaction.py`): `summary`,
                     `through` (the seq of its own `request.sent`: remembered
                     entries from it on are sent whole), `by` (who asked, as its
                     `compaction.started` says) and `compaction`. No turn (an older one
                     is in its compaction's turn, and names no compaction).
                     From here on, what the gem remembers before `through` is sent as
                     the summary. Like a reset, it cannot be lost: the compaction is
                     done only once it is stored (`record_compacted`).
- `turn.closed`      the reply was settled into what the gem remembers: `finished`,
                     `cut` or `failed`. What is kept of it is not written here: it is
                     the turn's `gem.said` entries, and a cut reply with none of them
                     left nothing.
- `compaction.ended` the compaction is over, written last whatever happened: `outcome`
                     `done`, `failed` or `cut`, and the `error` if it failed. No turn.

What a `request.done` holds against the `gem.said` that keeps what was delivered, why a
`turn.closed` can come before the `request.done` it cut, and why a cut request has no
usage (None, unknown) are in the contract.

Each gem's entries are numbered here, in one place: a reply being written is not the
only thing that adds to a log. A tool call that outlives its reply adds to it when
nobody holds the gem. A gem's numbers are read from the database the first time the gem
is used, and counted in memory from then on. This process is the only one that writes.

Writing: every entry is numbered and told to whoever listens at once, and written to
the database behind the reply's back, in order. Nothing waits for it, with one
exception: whoever holds a conversation waits, before it lets the gem go or sends a
reply's last frame, until what the gem remembers is stored (`stored`). The two kinds of
entry differ in what a failed write means:

- What happened is lost, and nothing fails for it. Writing it down never holds a reply
  up and never fails one.
- What the gem remembers is kept and tried again, in order, and `stored` raises while it
  is not stored. Nothing remembered is ever stored ahead of something remembered before
  it, so what is stored of a conversation is always a start of it, and a tool call is
  never stored without its result. A `cache.cold` is kept the same way (`MUST_STORE`).
"""

import asyncio
import contextlib
import functools
import json
import logging
import time
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from bson import ObjectId

from app.entities.cold_start import Reason
from app.entities.conversation_store import (
    COLD,
    COMPACTED,
    EVENT_CAME,
    REMEMBERED,
    RESET,
    ConversationStoreClass,
    LogEntry,
    LogKind,
    remembered,
    stamp,
)
from app.entities.history import Added, Mode
from app.entities.instructions import Layer
from app.entities.loop import ToolCall
from app.entities.model import (
    MODELS,
    Item,
    ModelCall,
    ModelName,
    Provider,
    ProviderStreamError,
    Thinking,
    Usage,
    is_reasoning,
)
from app.entities.prices import PRICED, cost, search_cost
from app.entities.tools import SearchTry, Tool

__all__ = [
    "Cause",
    "CompactedBy",
    "CompactionRecord",
    "Listener",
    "LogEntityClass",
    "Recording",
    "RequestRecord",
    "TurnRecord",
]

logger = logging.getLogger(__name__)

# The kinds of entry that must be stored, and are kept and tried again until they are:
# what the gem remembers, and a cold start, which decides how it is sent.
MUST_STORE: tuple[str, ...] = (*REMEMBERED, COLD)

# Is told each entry as it is written down: the gem's id, and the entry as a client is
# shown it.
type Listener = Callable[[str, dict[str, Any]], Coroutine[Any, Any, None]]

# What opened a turn.
type OpenedBy = Literal["user", "gem", "background_result", "event", "boss"]

# Who asked for a compaction: the user, a worker's boss, or nobody, as a worker past its
# line is compacted by itself (`auto`).
type CompactedBy = Literal["user", "boss", "auto"]


@dataclass(frozen=True, slots=True)
class Cause:
    """What opened a turn with nothing new from the user: the results and events it
    tells, or for a worker's task, the boss's call that sent it."""

    # The `seq` of the `event.came` of each event told.
    events: tuple[int, ...] = ()
    # The `call_id` of each call whose late result is told: the call the model made,
    # which its stub `delivers`, not the stub's own.
    calls: tuple[str, ...] = ()
    # For a worker's task: its boss's id, the `call_id` of the boss's `send_worker`
    # call, and the `seq` of the boss's `worker.sent` (None if it was not written down).
    gem: str | None = None
    call_id: str | None = None
    sent: int | None = None

    def shown(self) -> dict[str, Any]:
        """As `turn.opened` holds it: only what there is."""
        shown: dict[str, Any] = {}
        if self.events:
            shown["events"] = list(self.events)
        if self.calls:
            shown["calls"] = list(self.calls)
        if self.gem is not None:
            shown |= {"gem": self.gem, "call_id": self.call_id, "sent": self.sent}
        return shown


class _Gem:
    """What is kept in memory of one gem's log."""

    def __init__(
        self,
        seq: int,
        turn: int,
        request: int,
        settings: dict[str, Any],
        requested: dict[str, Any] | None,
    ) -> None:
        self.next = seq  # the next entry's number
        self.turn = turn  # the last turn's number
        self.request = request  # the last request's number
        # The model, instructions and tools as they were last written down.
        self.settings = settings
        # Those the gem's last request was made with, since it was last reset, but for a
        # compaction's own: what a cache could hold. None if there was none.
        self.requested = requested
        # Entries not written to the database yet, in order.
        self.pending: list[LogEntry] = []
        self.writing: asyncio.Task[None] | None = None
        # Remembered entries that a write failed to store, in order, and what stopped
        # it. They are tried again, ahead of anything remembered after them.
        self.unstored: list[LogEntry] = []
        self.fault: Exception | None = None
        # The number of the last entry handed out when what could not be stored was
        # given up (see `give_up`). Nothing remembered up to it is held to be tried
        # again, whatever becomes of a write that was on its way at that moment.
        self.given_up = -1
        # The number of the latest reset written down in this process, or -1.
        self.reset = -1


class LogEntityClass:
    def __init__(self, store: ConversationStoreClass) -> None:
        self._store = store
        self._gems: dict[ObjectId, _Gem] = {}
        self._listeners: set[Listener] = set()
        # Telling listeners runs on its own, so a slow socket holds up nothing.
        self._telling: set[asyncio.Task[None]] = set()

    def listen(self, listener: Listener) -> None:
        """Tell `listener` each entry as it is written down, until `ignore`."""
        self._listeners.add(listener)

    def ignore(self, listener: Listener) -> None:
        self._listeners.discard(listener)

    async def open(self, gem_id: ObjectId) -> None:
        """Read where the gem's log stands, if this is the first use of it."""
        if gem_id in self._gems:
            return
        # Asked together: this is waited for before a call opens. A turn's or a
        # request's own entry may have been lost while others that name it were
        # stored, so its number is read from every entry that could name it.
        last, turn, changes, requested, requests = await asyncio.gather(
            self._store.last(gem_id),
            self._store.last_turn(gem_id),
            self._store.of_kind(gem_id, "settings.changed"),
            self._store.last_request(gem_id),
            asyncio.gather(
                self._store.last(gem_id, "request.sent"),
                self._store.last(gem_id, "request.done"),
                self._store.last(gem_id, "tool.started"),
            ),
        )
        settings: dict[str, Any] = {}
        # What the last request that could keep a cache was made with: the changes
        # written before it.
        at_request: dict[str, Any] | None = None
        for changed in changes:
            if requested is not None and at_request is None and changed.seq > requested.seq:
                at_request = dict(settings)
            settings.update(changed.data)
        if requested is not None and at_request is None:
            at_request = dict(settings)
        # Another task may have read it, and counted on, while this one waited.
        self._gems.setdefault(
            gem_id,
            _Gem(
                seq=0 if last is None else last.seq + 1,
                turn=turn,
                request=max(
                    (
                        int(named.data.get("request") or 0)
                        for named in requests
                        if named is not None
                    ),
                    default=0,
                ),
                settings=settings,
                requested=at_request,
            ),
        )

    def take(self, gem_id: ObjectId, count: int = 1) -> range:
        """The next `count` numbers of the gem's log, which must be open."""
        kept = self._gems[gem_id]
        first = kept.next
        kept.next = first + count
        return range(first, first + count)

    def recording(self, gem_id: ObjectId, mode: Mode) -> "Recording":
        """What one conversation with the gem, in `mode`, writes down. The log must be open."""
        return Recording(self, gem_id, mode)

    def note(
        self, gem_id: ObjectId, kind: LogKind, turn: int | None, data: dict[str, Any]
    ) -> int | None:
        """Write down one thing that happened, and return its number. It never raises, and
        never waits.

        Nothing is written of a gem whose log is not open: its number is then None.
        """
        try:
            if gem_id not in self._gems:
                return None
            (seq,) = self.take(gem_id)
            self._add(
                LogEntry(
                    gem_id=gem_id, kind=kind, seq=seq, at=datetime.now(UTC), turn=turn, data=data
                )
            )
            return seq
        except Exception:
            logger.warning("a %s of gem %s could not be written down", kind, gem_id, exc_info=True)
            return None

    def remember(self, gem_id: ObjectId, added: Added, mode: Mode) -> None:
        """One item has joined the gem's history, in `mode`: it is remembered from here on.

        It is numbered now, so the log has it in the order the model is sent it, and
        written behind the caller's back (see `stored`). Nothing is remembered of a gem
        whose log is not open.
        """
        if gem_id not in self._gems:
            return
        (seq,) = self.take(gem_id)
        self._add(remembered(gem_id, seq, added, mode))

    def record_cold(self, gem_id: ObjectId, reason: Reason, before: int) -> None:
        """Write down that the conversation starts cold, with the line it draws.

        It is kept like what the gem remembers, and in order with it: `stored` raises
        while it is not stored, and whoever holds the conversation fails for it. Nothing
        is written of a gem whose log is not open.
        """
        if gem_id not in self._gems:
            return
        (seq,) = self.take(gem_id)
        self._add(
            LogEntry(
                gem_id=gem_id,
                kind=COLD,
                seq=seq,
                at=datetime.now(UTC),
                data={"reason": reason, "before": before},
            )
        )

    async def record_reset(self, gem_id: ObjectId) -> int:
        """Write down that the gem is reset, once it is stored. Return its number.

        The log must be open. This is not something that happened, to be lost if it
        cannot be written: the gem's conversation starts after it. So it is written at
        once, and raises if it could not be stored.
        """
        (seq,) = self.take(gem_id)
        entry = LogEntry(gem_id=gem_id, kind=RESET, seq=seq, at=datetime.now(UTC))
        await self._store.write([entry])
        kept = self._gems[gem_id]
        kept.reset = max(kept.reset, seq)
        kept.requested = None
        self._tell(gem_id, entry.shown())
        return seq

    async def record_compacted(
        self,
        gem_id: ObjectId,
        compaction: int,
        *,
        summary: str,
        through: int,
        by: CompactedBy = "user",
    ) -> int:
        """Write down that the conversation is compacted, once it is stored. Return its number.

        `compaction` is the compaction's id (its `compaction.started`), and `by` who
        asked for it. The log must be
        open. Like a reset, it decides what the model is sent from here
        on, so it is written at once, and raises if it could not be stored. A write
        that is under way is finished, even when whoever waits for it is stopped.
        """
        (seq,) = self.take(gem_id)
        entry = LogEntry(
            gem_id=gem_id,
            kind=COMPACTED,
            seq=seq,
            at=datetime.now(UTC),
            data={"summary": summary, "through": through, "by": by, "compaction": compaction},
        )
        await asyncio.shield(self._store.write([entry]))
        self._tell(gem_id, entry.shown())
        return seq

    async def record_event(self, gem_id: ObjectId, data: dict[str, Any]) -> LogEntry:
        """Write down that an event came in for the gem, once it is stored. Return its entry.

        The log must be open. Like a reset, this is not to be lost: whoever brought the
        event is told it is kept only once it is. So it is written at once, on its own,
        and raises if it could not be stored. It is not held with what the gem
        remembers, so a reply that cannot be stored never takes it down with it.
        """
        (seq,) = self.take(gem_id)
        entry = LogEntry(gem_id=gem_id, kind=EVENT_CAME, seq=seq, at=datetime.now(UTC), data=data)
        await self._store.write([entry])
        self._tell(gem_id, entry.shown())
        return entry

    def latest(self, gem_id: ObjectId) -> int | None:
        """The number of the gem's latest entry, written or not. None if its log is not open."""
        kept = self._gems.get(gem_id)
        return None if kept is None else kept.next - 1

    def reset_since(self, gem_id: ObjectId, seq: int) -> bool:
        """Whether the gem was reset after entry `seq` in this process, or its log is not open."""
        kept = self._gems.get(gem_id)
        return kept is None or kept.reset > seq

    async def written(self, gem_id: ObjectId | None = None) -> None:
        """Wait until every entry so far has been written, or could not be: of one gem, or all."""
        for key, kept in list(self._gems.items()):
            if gem_id is not None and key != gem_id:
                continue
            while kept.writing is not None and not kept.writing.done():
                await asyncio.wait({kept.writing})

    async def stored(self, gem_id: ObjectId) -> None:
        """Wait until everything the gem remembers so far is in the database.

        Raises what stopped it, if something of it could not be stored. It is tried
        once more first, and stays to be tried again: see `give_up`.
        """
        kept = self._gems.get(gem_id)
        if kept is None:
            return
        await self.written(gem_id)
        if kept.unstored:
            self._start_writing(gem_id, kept)
            await self.written(gem_id)
        if kept.unstored:
            raise kept.fault or RuntimeError("the gem's conversation could not be stored")

    def give_up(self, gem_id: ObjectId) -> list[LogEntry]:
        """Drop what the gem remembers and is not stored. Return what was dropped.

        Whoever was holding the conversation has failed for it, or was stopped, and will
        not try again. What comes next starts from what is stored, so none of this may
        be stored later: not what was held back, not what still waits to be written,
        and not what a write on its way at this moment turns out to have failed to
        store. (If that write succeeds, what it carried is stored, and whoever reads the
        conversation next waits for it and reads it.)
        """
        kept = self._gems.get(gem_id)
        if kept is None:
            return []
        waiting = [entry for entry in kept.pending if entry.kind in MUST_STORE]
        dropped = [*kept.unstored, *waiting]
        kept.pending = [entry for entry in kept.pending if entry.kind not in MUST_STORE]
        kept.unstored, kept.fault = [], None
        kept.given_up = kept.next - 1
        return dropped

    def turn_number(self, gem_id: ObjectId) -> int | None:
        """Take the gem's next turn number. None if its log is not open."""
        kept = self._gems.get(gem_id)
        if kept is None:
            return None
        kept.turn += 1
        return kept.turn

    def request_number(self, gem_id: ObjectId) -> int | None:
        kept = self._gems.get(gem_id)
        if kept is None:
            return None
        kept.request += 1
        return kept.request

    def settings_changed(self, gem_id: ObjectId, current: dict[str, Any]) -> dict[str, Any]:
        """The parts of `current` that differ from what was last written down, now kept."""
        kept = self._gems.get(gem_id)
        if kept is None:
            return {}
        changed = {
            part: value for part, value in current.items() if kept.settings.get(part) != value
        }
        kept.settings.update(changed)
        return changed

    def changed_since_request(self, gem_id: ObjectId, current: dict[str, Any]) -> bool:
        """Whether `current` differs from what the gem's last request was made with.

        A compaction's own request is not counted: it reads no cache and writes none.
        False if the gem has had no other request since it was last reset.
        """
        kept = self._gems.get(gem_id)
        if kept is None or kept.requested is None:
            return False
        requested = kept.requested
        return any(requested.get(part) != value for part, value in current.items())

    def sent_with(self, gem_id: ObjectId, current: dict[str, Any]) -> None:
        """The gem's request, not a compaction's own, is made with `current`."""
        kept = self._gems.get(gem_id)
        if kept is not None:
            kept.requested = dict(current)

    def _add(self, entry: LogEntry) -> None:
        """Tell whoever listens of an entry, and have it written."""
        kept = self._gems[entry.gem_id]
        kept.pending.append(entry)
        self._tell(entry.gem_id, entry.shown())
        self._start_writing(entry.gem_id, kept)

    def _start_writing(self, gem_id: ObjectId, kept: _Gem) -> None:
        if kept.writing is None or kept.writing.done():
            kept.writing = asyncio.get_running_loop().create_task(self._write(gem_id, kept))

    async def _write(self, gem_id: ObjectId, kept: _Gem) -> None:
        # What could not be stored before is tried again each time this runs, once.
        again = True
        while kept.pending or (again and kept.unstored):
            again = False
            # In order, and what was held back first: nothing remembered is stored
            # ahead of something remembered before it.
            held, kept.unstored = kept.unstored, []
            batch, kept.pending = [*held, *kept.pending], []
            try:
                await self._store.write(batch)
                kept.fault = None
            except BaseException as exc:
                # What happened is lost. What the gem remembers is not: it is held, and
                # whoever waits for it to be stored is told (see `stored`). Unless it
                # was given up while this write was on its way.
                kept.unstored = [
                    entry
                    for entry in batch
                    if entry.kind in MUST_STORE and entry.seq > kept.given_up
                ]
                if any(entry.kind == "settings.changed" for entry in batch):
                    # A change that was not written down is not known to the log, so
                    # the next request says everything it is made with again.
                    kept.settings = {}
                if not isinstance(exc, Exception):
                    # This writer was stopped, not the write refused. What it held is
                    # kept for the next one, and nobody is told it is stored.
                    raise
                if kept.unstored:
                    kept.fault = exc
                logger.warning(
                    "%d entries of gem %s's log could not be written", len(batch), gem_id
                )

    def _tell(self, gem_id: ObjectId, entry: dict[str, Any]) -> None:
        for listener in list(self._listeners):
            telling = asyncio.get_running_loop().create_task(listener(str(gem_id), entry))
            self._telling.add(telling)
            telling.add_done_callback(_told)
            telling.add_done_callback(self._telling.discard)


def _told(telling: asyncio.Task[None]) -> None:
    """A listener that has gone or failed is no reason to stop writing down."""
    if not telling.cancelled():
        telling.exception()


def _now() -> str:
    return stamp(datetime.now(UTC))


def _usage(usage: Usage | None) -> dict[str, int | None] | None:
    """The tokens a request was charged for, as a `request.done` or `search.ran` has them."""
    if usage is None:
        return None
    return {
        "input": usage.input,
        "cache_read": usage.cache_read,
        "cache_write": usage.cache_write,
        "output": usage.output,
        "thinking": usage.thinking,
    }


def _search_cost(tried: SearchTry) -> Decimal | None:
    """What a try of a web search cost, or None if it is not known.

    Only a try that is done has one: one that failed or was stopped may have been
    charged or not. OpenAI's is its searches and the tokens of the model that ran them,
    Parallel's its searches at the price of the mode it ran in.
    """
    if tried.outcome != "done":
        return None
    if tried.service == "openai":
        tokens = None if tried.model is None else cost(tried.model, tried.usage)
        return search_cost("openai", tried.calls, tokens=tokens)
    return search_cost(f"parallel {tried.mode}", tried.calls, results=tried.sources or 0)


class Recording:
    """What one conversation writes down of a gem. Made with no log, it writes nothing."""

    def __init__(
        self, log: LogEntityClass | None = None, gem_id: ObjectId | None = None, mode: Mode = "chat"
    ) -> None:
        self._log = log
        self._gem_id = gem_id
        self.mode: Mode = mode
        self._model: ModelName | None = None
        # The provider of the model, once the conversation is described.
        self.provider: Provider | None = None
        # Whether the conversation started cold (`cold`).
        self.started_cold = False
        self._settings: Callable[[], dict[str, Any]] | None = None

    def describe(
        self,
        *,
        model: ModelName,
        via: Callable[[], str],
        layers: Sequence[Layer],
        tools: Sequence[Tool],
        thinking: Thinking | None = None,
        announce: bool = True,
    ) -> bool:
        """Say what the conversation's requests are made with, and write down what changed.

        `via` is asked again at every request: the way to a provider can change while a
        call is open. `thinking` is the gem's level, or None for what the model does by
        itself. When `announce` is false, the next request writes any change.
        Otherwise returns whether anything
        differs from what the gem's last request was made with, not counting a
        compaction's own: the conversation then starts cold. That is not always what was
        last written down: a compaction writes down a change too, and caches nothing.
        """
        self._model = model
        provider = self.provider = next(info.provider for info in MODELS if info.name == model)
        instructions = [{"name": layer.name, "text": layer.text} for layer in layers]
        told = [
            {
                "name": tool.spec.name,
                "description": tool.spec.description,
                # As text, laid out one way every time: a schema's own keys are not
                # ones a database takes, and it is compared and shown as text.
                "parameters": json.dumps(tool.spec.parameters, indent=2, sort_keys=True),
                "connection": tool.connection,
                "deferred": tool.spec.deferred,
            }
            for tool in tools
        ]

        def settings() -> dict[str, Any]:
            return {
                "model": {"name": model, "provider": provider, "via": via()},
                "instructions": instructions,
                "tools": told,
                "thinking": thinking,
            }

        self._settings = settings
        # The instructions and the tools are the first thing a model is sent, so a change
        # of them is written down first too: before the turn, and before anything of the
        # conversation is remembered. It belongs to no turn, and holds from here on.
        if not announce:
            return False
        self._changes(None)
        with contextlib.suppress(Exception):
            if self._log is not None and self._gem_id is not None:
                return self._log.changed_since_request(self._gem_id, settings())
        return False

    def _changes(self, turn: int | None) -> None:
        """Write down what the requests are made with now, if it differs from the last."""
        with contextlib.suppress(Exception):
            if self._log is not None and self._gem_id is not None and self._settings is not None:
                changed = self._log.settings_changed(self._gem_id, self._settings())
                if changed:
                    self.note("settings.changed", turn, changed)

    def cold(self, reason: Reason, before: int) -> None:
        """The conversation starts cold: results before `before` are sent expired from here on."""
        self.started_cold = True
        if self._log is not None and self._gem_id is not None:
            self._log.record_cold(self._gem_id, reason, before)

    def call_opened(self) -> None:
        self.note("call.opened", None, {})

    def call_closed(self) -> None:
        self.note("call.closed", None, {})

    def remember(self, added: Added) -> None:
        """An item has joined the conversation's history: the gem remembers it from here on."""
        if self._log is not None and self._gem_id is not None:
            self._log.remember(self._gem_id, added, self.mode)

    def turn(
        self, by: OpenedBy, cause: Cause | None = None, *, number: int | None = None
    ) -> "TurnRecord":
        """A reply is asked for: open its turn. `cause` is what opened it, if it says.

        `number` is the turn's number, if it was taken before (`turn_number`), as for a
        worker's task, whose boss writes it down first.
        """
        if number is None and self._log is not None and self._gem_id is not None:
            number = self._log.turn_number(self._gem_id)
        record = TurnRecord(self, number)
        data: dict[str, Any] = {"by": by, "mode": self.mode}
        if cause is not None and (shown := cause.shown()):
            data["cause"] = shown
        self.note("turn.opened", number, data)
        return record

    def compaction(self, by: CompactedBy = "user") -> "CompactionRecord":
        """A compaction `by` someone begins: write that down. Its number is its id."""
        return CompactionRecord(self, self.note("compaction.started", None, {"by": by}))

    def note(self, kind: LogKind, turn: int | None, data: dict[str, Any]) -> int | None:
        """Write down one thing that happened, and return its number, if it has one."""
        if self._log is not None and self._gem_id is not None:
            return self._log.note(self._gem_id, kind, turn, data)
        return None

    def request(
        self,
        turn: int | None,
        items: Sequence[Item],
        think: bool,
        *,
        compaction: int | None = None,
        attempt: int = 1,
        number: int | None = None,
    ) -> "RequestRecord":
        """A request is about to be sent: write down what changed, and that it is sent.

        Most changes are written when the conversation is described. The request's
        turn owns any change at send time, including the provider route or a fallback.
        Retries keep the request number and advance the attempt number.

        It is sent `items`, which are what the gem remembers by now: every one of them
        is in the log already, before this entry, except reasoning, which lives for one
        reply and is never remembered. A compaction's own request belongs to no turn,
        and names the compaction instead (`compaction`).
        """
        seq = None
        self._changes(turn)
        with contextlib.suppress(Exception):
            if self._log is not None and self._gem_id is not None:
                if number is None:
                    number = self._log.request_number(self._gem_id)
                data: dict[str, Any] = {
                    "request": number,
                    "attempt": attempt,
                    "think": think,
                    # Only what a request can be rebuilt from: reasoning is never
                    # remembered, and cannot be.
                    "count": sum(1 for item in items if not is_reasoning(item)),
                }
                if compaction is not None:
                    data["compaction"] = compaction
                seq = self.note("request.sent", turn, data)
                if compaction is None and self._settings is not None:
                    self._log.sent_with(self._gem_id, self._settings())
        record = RequestRecord(self, turn, number, self._model, compaction, attempt)
        record.seq = seq
        return record


class TurnRecord:
    """What is written down of one turn: one reply, from when it is asked for.

    It is what the loop writes a reply's requests and tool calls down with (see
    `loop.Record`).
    """

    def __init__(self, recording: Recording, number: int | None) -> None:
        self._recording = recording
        self.number = number
        self._request: int | None = None
        self._error: str | None = None
        self._closed = False

    def sent(self, items: Sequence[Item], think: bool, *, attempt: int = 1) -> "RequestRecord":
        request = self._recording.request(
            self.number,
            items,
            think,
            attempt=attempt,
            number=self._request if attempt > 1 else None,
        )
        self._request = request.number
        return request

    def tool(self, call: ToolCall) -> None:
        """A tool call has started running: write that down, and its end when it comes."""
        with contextlib.suppress(Exception):
            self._recording.note(
                "tool.started",
                self.number,
                {
                    "request": self._request,
                    "call_id": call.call_id,
                    "name": call.name,
                    "connection": None if call.tool is None else call.tool.connection,
                },
            )
            if call.running is not None:
                began = time.monotonic()
                call.running.add_done_callback(functools.partial(self._tool_done, call, began))

    def tried(self, call: ToolCall, tried: SearchTry) -> None:
        """A try of a web search ended: write down which service ran it, how it went, and
        what it cost."""
        priced = None
        # A cost that cannot be worked out is unknown. The try is still written.
        with contextlib.suppress(Exception):
            priced = _search_cost(tried)
        with contextlib.suppress(Exception):
            self._recording.note(
                "search.ran",
                self.number,
                {
                    "call_id": call.call_id,
                    "attempt": tried.attempt,
                    "service": tried.service,
                    "model": tried.model,
                    "outcome": tried.outcome,
                    "error": tried.error,
                    "seconds": tried.seconds,
                    "sources": tried.sources,
                    "usage": _usage(tried.usage),
                    "calls": tried.calls,
                    "via": tried.via,
                    "cost_usd": None if priced is None else float(priced),
                    "priced": None if priced is None else PRICED,
                },
            )

    def backgrounded(self, call: ToolCall) -> None:
        """The reply is over and the call still runs: it carries on in the background."""
        with contextlib.suppress(Exception):
            self._recording.note("tool.backgrounded", self.number, {"call_id": call.call_id})

    def failed(self, error: BaseException) -> None:
        """The reply failed. Said when its turn is closed."""
        self._error = str(error) or type(error).__name__

    def closed(self, *, finished: bool, kept: str | None) -> None:
        """The reply is settled. `kept` is the text kept of a cut reply, None if it was not cut.

        It says how the turn closed, and is not written down itself: the entries that
        remember the reply hold it.
        """
        if self._closed:
            return
        self._closed = True
        if self._error is not None:
            outcome = "failed"
        elif finished and kept is None:
            outcome = "finished"
        else:
            outcome = "cut"
        self._recording.note("turn.closed", self.number, {"outcome": outcome, "error": self._error})

    def _tool_done(self, call: ToolCall, began: float, ran: asyncio.Task[str]) -> None:
        with contextlib.suppress(Exception):
            if ran.cancelled():
                outcome, result = "cancelled", None
            elif ran.exception() is not None:
                outcome, result = "failed", str(ran.exception())
            else:
                outcome, result = ("failed" if call.failed else "done"), ran.result()
            # Whether its reply was over before it was: it went on in the background.
            background = call.mark == "placeholder"
            data: dict[str, Any] = {
                "call_id": call.call_id,
                "outcome": outcome,
                "seconds": round(time.monotonic() - began, 3),
                "background": background,
            }
            if background and result is not None:
                # Nothing remembers it yet: it waits to be told, and until it is, this
                # is the one place it is written. A result that came within its reply
                # is in the entry that remembers it.
                data["result"] = result
            self._recording.note("tool.done", self.number, data)


class CompactionRecord:
    """What is written down of one compaction, from when it begins.

    A compaction is no turn: its entries name it (`compaction`) by the number of its
    `compaction.started`, which is `seq`, and belong to no turn. None if it was not
    written down.
    """

    def __init__(self, recording: Recording, seq: int | None) -> None:
        self._recording = recording
        self.seq = seq
        self._error: str | None = None
        self._ended = False
        self._request: int | None = None

    def sent(self, items: Sequence[Item], *, attempt: int = 1) -> "RequestRecord":
        """The summary request is about to be sent."""
        request = self._recording.request(
            None, items, False, compaction=self.seq, attempt=attempt, number=self._request
        )
        self._request = request.number
        return request

    def failed(self, error: BaseException) -> None:
        """The compaction failed. Said when it ends; the first error is the one said."""
        if self._error is None:
            self._error = str(error) or type(error).__name__

    def ended(self, *, done: bool) -> None:
        """The compaction is over: `done`, or `failed`, or `cut` if it was stopped.

        Written once, last, whatever happened.
        """
        if self._ended:
            return
        self._ended = True
        if self._error is not None:
            outcome = "failed"
        elif done:
            outcome = "done"
        else:
            outcome = "cut"
        self._recording.note(
            "compaction.ended",
            None,
            {"compaction": self.seq, "outcome": outcome, "error": self._error},
        )


class RequestRecord:
    """What is written down of one request to a model, from when it is sent."""

    def __init__(
        self,
        recording: Recording,
        turn: int | None,
        number: int | None,
        model: ModelName | None,
        compaction: int | None = None,
        attempt: int = 1,
    ) -> None:
        self._recording = recording
        self._turn = turn
        self.number = number
        self._attempt = attempt
        # The compaction it is the summary request of, if it is one.
        self._compaction = compaction
        # The number of its `request.sent` in the gem's log, once that is written down.
        self.seq: int | None = None
        self._model: ModelName | None = model
        self._first: str | None = None
        self._ended = False

    def first(self) -> None:
        """The first of the model's output has come."""
        if self._first is None:
            self._first = _now()

    def done(
        self, text: str, calls: Sequence[ModelCall], usage: Usage | None, reasoning: str = ""
    ) -> None:
        """The model finished."""
        self._end("done", text, calls, usage, None, reasoning)

    def stopped(self, text: str, error: BaseException) -> None:
        """The request did not finish: it failed, or it was cut while the model produced."""
        if isinstance(error, asyncio.CancelledError | GeneratorExit):
            self._end("cut", text, [], None, None)
        else:
            usage = error.usage if isinstance(error, ProviderStreamError) else None
            self._end("failed", text, [], usage, str(error) or type(error).__name__)

    def _end(
        self,
        outcome: str,
        text: str,
        calls: Sequence[ModelCall],
        usage: Usage | None,
        error: str | None,
        reasoning: str = "",
    ) -> None:
        if self._ended:
            return
        self._ended = True
        priced = None
        # A cost that cannot be worked out is unknown. The request's end is still written.
        with contextlib.suppress(Exception):
            priced = None if self._model is None else cost(self._model, usage)
        with contextlib.suppress(Exception):
            data: dict[str, Any] = {
                "request": self.number,
                "attempt": self._attempt,
                "outcome": outcome,
                "text": text,
                # What the model reasoned, readable: never remembered as the gem's.
                "reasoning": reasoning or None,
                "calls": [
                    {"call_id": call.call_id, "name": call.name, "arguments": call.arguments}
                    for call in calls
                ],
                "first_token_at": self._first,
                "usage": _usage(usage),
                "cost_usd": None if priced is None else float(priced),
                "priced": None if priced is None else PRICED,
                "error": error,
            }
            if self._compaction is not None:
                data["compaction"] = self._compaction
            self._recording.note("request.done", self._turn, data)
