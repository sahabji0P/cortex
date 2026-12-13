"""
Chat entity: written chat with the gems, one reply at a time for each gem.

The database is the truth, not the connection: every reply is made by the shared loop
(see `written_ent.py`) from the gem's config, the Darbar text and its conversation as
they are stored now, and what was delivered is added back (see docs/architecture.md,
"One conversation"). What is kept in memory, the reply in progress and the calls still
running, is in `conversation_ent.py`. While a call holds the gem, a message gets
`chat.error`.

A tool call outlives a reply that is cut, as in a call, and by the same code (see
`late_results.py`): once no reply is being written to the gem, its result is told in a
reply of its own, sent to the socket of the latest message, or goes in ahead of a
message waiting. Stubs, placeholders and cancels are read by their arguments and
marks, never by their wording.

An event that came in for one of the gem's watches (see `pending_events.py`) is told the
same way, after the late results waiting with it, with one difference: nobody has to be
there. A gem that is quiet is woken by the event itself, and its reply is written and
stored even when no client is there: it is sent to every client that is open, whether
it has written to the gem or not, and to nobody if none is. A client that goes does not
cut it.
Events that come while a reply is being written all wait for the next turn, and are told
in one reply. An event waiting when a message comes goes in ahead of the message, and
the reply to the message tells it.

A worker's task (see `worker_ent.py`) runs here too, as a turn of the worker's own
conversation, the way a reply an event wakes runs: sent to every client that is open,
and written and stored even when none is. It begins with `chat.task`, and the task is
the message it answers, from the worker's boss. Its boss can stop it: its tool calls
still running are stopped with it. A worker takes tasks only from its boss: a message to
one is answered with `chat.error`.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from bson import ObjectId
from pydantic import BaseModel, Field, ValidationError

from app.adapters.anthropic_adp import AnthropicAdapterClass
from app.adapters.openai_adp import OpenAIAdapterClass
from app.adapters.parallel_adp import ParallelAdapterClass
from app.adapters.subq_adp import SubQAdapterClass
from app.config import settings
from app.core.errors import NotFoundError
from app.entities.connection_ent import ConnectionEntityClass
from app.entities.conversation_ent import ConversationEntityClass, Stored, Writer, gem_key
from app.entities.darbar_ent import DarbarEntityClass
from app.entities.gem_ent import GemConfig, GemEntityClass
from app.entities.gem_log import Cause, Recording
from app.entities.history import Mode, TimeTold, mode_line, shown, told
from app.entities.instructions import Layer, instruction_layers, joined
from app.entities.late_results import LateResult
from app.entities.model import (
    LLM,
    MODELS,
    Item,
    Model,
    ModelName,
    adapter_for,
    is_openai,
    model_for,
    provider_of,
)
from app.entities.pending_events import PendingEvent, told_events
from app.entities.tools import Toolbox, gem_toolbox
from app.entities.watch_ent import WatchEntityClass
from app.entities.worker_ent import Task, Worked, WorkerEntityClass
from app.entities.written_ent import Progress, WrittenConversation, WrittenEvent

__all__ = ["ChatEntityClass", "ChatEvent", "ChatTurn", "Deliver", "NextRequest", "Ready"]


class ChatEvent(BaseModel):
    """One frame about a gem's reply, for the client that sent the message.

    - `chat.result` a search the gem started in an earlier reply has come back, and a
                    reply about it follows, unasked. `text` is what the search showed
                    (its query). A result told in the reply to a message has none
    - `chat.event`  an event one of the gem's watches caught has come in, and a reply
                    about it follows, unasked. `text` says what came in. An event told
                    in the reply to a message has none
    - `chat.task`   a worker's boss sent it a task, and the worker's reply follows.
                    `text` is the task, and `boss` the boss's id
    - `chat.text`   the next piece of the reply, as it is written
    - `chat.tool`   the gem is using a tool. `text` says what, such as what a search
                    looks up
    - `chat.done`   the reply is complete. `text` is the whole reply
    - `chat.cut`    the reply was cut off by a new message. `text` is what is kept of
                    it (just "…" if nothing is)
    - `chat.error`  no reply can be made, or the reply failed. `text` is the reason

    `gem` is the gem's id as the client sent it.
    """

    type: Literal[
        "chat.result",
        "chat.event",
        "chat.task",
        "chat.text",
        "chat.tool",
        "chat.done",
        "chat.cut",
        "chat.error",
    ]
    gem: str
    text: str
    # Only `chat.task` has it: no other frame is sent with it.
    boss: str | None = Field(default=None, exclude_if=lambda boss: boss is None)


# Sends one frame to the client that sent the message. It raises if the client is gone.
type Deliver = Callable[[ChatEvent], Awaitable[None]]


class ChatTurn:
    """One reply of a gem's, from when it is asked for until it is stored.

    Most answer a message. One with no message tells the user of late search results,
    or of events that came in. A worker's answers a task from its boss.
    """

    def __init__(self, boss: str | None = None) -> None:
        # Set once the reply is stored and its last frame sent (or could not be).
        self.over = asyncio.Event()
        self._cut = False
        self._stop = False
        self._conversation: WrittenConversation | None = None
        # For a worker's task: its boss's id, and how the task ended, once it is over.
        self.boss = boss
        self.worked: Worked | None = None
        # The task answering it. Kept so it is not lost while it runs.
        self.task: asyncio.Task[None] | None = None
        # Set once the turn is taken up: from then on it may add to the gem's
        # conversation, so what the gem would be sent next may have changed. A turn
        # refused before that changes nothing.
        self.taken_up = False
        # For a reply with no message: the client it is being written for. A reply to a
        # message is cut by whoever sent it. This one nobody asked for, so it is cut
        # when that client is known to have gone (see `ChatEntityClass.left`).
        self.unasked_for: Deliver | None = None

    @property
    def was_cut(self) -> bool:
        return self._cut

    def cut(self) -> None:
        """Cut the reply off where it is. One that has not begun yet is cut as it begins."""
        self._cut = True
        if self._conversation is not None:
            self._conversation.cut()

    def stop(self) -> None:
        """Cut the reply off, as `cut` does, and stop its tool calls still running."""
        self._cut = self._stop = True
        if self._conversation is not None:
            self._conversation.stop()

    def progress(self) -> Progress | None:
        """How far the reply has got, once it has begun. Looking changes nothing."""
        return None if self._conversation is None else self._conversation.progress()

    def begin(self, conversation: WrittenConversation) -> None:
        """The reply is about to be written in `conversation`."""
        self._conversation = conversation
        if self._stop:
            conversation.stop()
        elif self._cut:
            conversation.cut()


@dataclass(frozen=True, slots=True)
class Ready:
    """What a reply of a gem's is made with."""

    gem: GemConfig
    llm: LLM
    name: ModelName


@dataclass(frozen=True, slots=True)
class NextRequest:
    """What a gem's next request in writing is made with, and the items it is sent."""

    model: Model
    tools: Toolbox
    layers: list[Layer]
    record: Recording
    sent: list[Item]


class ChatEntityClass:
    def __init__(
        self,
        *,
        gems: GemEntityClass,
        darbar: DarbarEntityClass,
        conversations: ConversationEntityClass,
        openai: OpenAIAdapterClass,
        anthropic: AnthropicAdapterClass,
        subq: SubQAdapterClass,
        search: ParallelAdapterClass,
        connections: ConnectionEntityClass | None = None,
        watches: WatchEntityClass | None = None,
        workers: WorkerEntityClass | None = None,
    ) -> None:
        self._gems = gems
        self._darbar = darbar
        self._conversations = conversations
        self._openai = openai
        self._anthropic = anthropic
        self._subq = subq
        self._search = search
        # The tool servers gems can use. Without it, no gem is offered a connection's tools.
        self._connections = connections
        # A gem's watches. Without it, no gem is offered the tools to watch with.
        self._watches = watches
        # A gem's workers. Without it, no gem is offered the tools for them. Their tasks
        # run here.
        self._workers = workers
        if workers is not None:
            workers.run_tasks_with(self.work)
            workers.check_models_with(self.unusable)
        # The latest message to each gem, by `gem_key`: its id as the client spelled it,
        # and its client. A late result, or an event, is told to that client.
        self._latest: dict[str, tuple[str, Deliver]] = {}
        # Every client that is open, in the order they came. A reply an event woke goes
        # to all of them.
        self._open: list[Deliver] = []
        # A gem's late results and events are told here, in writing.
        conversations.tell_results_with(self._tell_when_quiet)

    def send(
        self, gem_id: str, text: str, deliver: Deliver, *, time_zone: str | None = None
    ) -> ChatTurn:
        """Send a message to a gem. Its reply's frames go to `deliver`, as it is written.

        `time_zone` is the user's, as the app sent it: the line that gives the time
        before the message, when one is due, is in it (see `history.py`).

        Returns at once. The reply ends with exactly one of `chat.done`, `chat.cut` or
        `chat.error`, and is stored before that frame is sent. `ChatTurn.over` is set
        once it is.

        A FIRST RULE, TO BE TRIED OUT, NOT A SETTLED ONE: a new message to a gem whose
        reply is still being written cuts that reply, as speaking over someone does in
        a call. The reply is kept as what was sent, ending in "…", its client gets
        `chat.cut`, and then the new message is answered. Messages that come faster
        than that are each cut in turn, in the order they came, without asking the
        model. A message is stored as it was sent, whatever became of its reply: the
        next message follows it, and its reply answers both (see `history.py`).

        A reply that tells of a late search result is cut the same way. Later replies of
        that kind go to the client of the latest message.

        While a call holds the gem, the message is answered with `chat.error` and kept
        nowhere, and the call is not disturbed. So is a message to a worker: it takes tasks
        only from its gem, and its task is not cut.
        """
        at = datetime.now(UTC)
        key = gem_key(gem_id)
        turn = ChatTurn()
        held = self._conversations.find(key)
        if held is not None and held.call is not None:
            turn.task = asyncio.create_task(self._refuse(turn, gem_id, deliver, _IN_A_CALL))
            return turn
        if held is not None and isinstance(held.writer, ChatTurn) and held.writer.boss is not None:
            turn.task = asyncio.create_task(self._refuse(turn, gem_id, deliver, _A_WORKER))
            return turn
        kept = self._conversations.gem(key)
        previous, kept.writer = kept.writer, turn
        if previous is not None:
            previous.cut()
        turn.task = asyncio.create_task(
            self._answer(turn, key, previous, gem_id, text, at, deliver, time_zone)
        )
        return turn

    async def _answer(
        self,
        turn: ChatTurn,
        key: str,
        previous: Writer | None,
        gem_id: str,
        text: str,
        at: datetime,
        deliver: Deliver,
        time_zone: str | None,
    ) -> None:
        tell = _teller(gem_id, deliver)
        try:
            # The reply before this one is stored first, so this one is made from it.
            if previous is not None:
                await previous.over.wait()
            ready = await self.ready(gem_id)
            if isinstance(ready, str):
                await tell("chat.error", ready)
                return
            if ready.gem.boss is not None:
                await tell("chat.error", _A_WORKER)
                return
            # Noted only for a gem that is there, so an id that names none keeps nothing.
            # Messages are answered in the order they came, so the last to note is the
            # latest. One that was cut is not noted: a newer message notes its own
            # client, and a client that has gone (which cuts its replies) is not to be
            # written to again.
            if not turn.was_cut:
                self._latest[key] = (gem_id, deliver)
            self._conversations.told_time_zone(key, time_zone)
            # A call lost to a restart is closed before the new message. Late results
            # and events waiting go in ahead of it, so the reply to it tells them too.
            # No `chat.result` or `chat.event` goes before that reply: the client takes
            # one as the start of a reply nobody asked for. A message cut already leaves
            # them to the next.
            kept = self._conversations.gem(key)
            results = [] if turn.was_cut else kept.late.take()
            turn.taken_up = True
            history, _ = await self._load(ready.gem.id, results, events=not turn.was_cut)
            await self._write(
                turn, key, ready, history, text, at, gem_id, deliver, time_zone=time_zone
            )
        except Exception as exc:
            # Anything else, such as the store being out of reach before the reply began.
            await tell("chat.error", f"no reply could be made: {exc}")
        finally:
            self._release(turn, key)

    async def _refuse(self, turn: ChatTurn, gem_id: str, deliver: Deliver, why: str) -> None:
        try:
            await _teller(gem_id, deliver)("chat.error", why)
        finally:
            turn.over.set()

    def work(self, task: Task) -> ChatTurn:
        """Run a worker's task as a turn of the worker's conversation. Returns at once.

        The turn takes the worker as a reply does: a reset or a compaction that holds it
        is waited for. Its frames go to every client open when it begins, and it is
        written and stored even with none: `chat.task` first, then the reply's frames,
        then exactly one of `chat.done`, `chat.cut` or `chat.error`. `ChatTurn.over` is
        set once it is stored, and `ChatTurn.worked` then says how it ended. Its boss
        stops it with `ChatTurn.stop`.
        """
        key = str(task.worker.id)
        turn = ChatTurn(boss=str(task.boss.id))
        kept = self._conversations.gem(key)
        previous, kept.writer = kept.writer, turn
        turn.task = asyncio.create_task(self._work(turn, key, previous, task))
        return turn

    async def _work(self, turn: ChatTurn, key: str, previous: Writer | None, task: Task) -> None:
        deliver = _to_all(self._open)
        worked = Worked("failed", "no reply could be made", None)
        try:
            # Not cut: only its boss cuts its task.
            if previous is not None:
                await previous.over.wait()
            frame = ChatEvent(type="chat.task", gem=key, text=task.text, boss=str(task.boss.id))
            await deliver(frame)
            ready = await self.ready(key)
            if isinstance(ready, str):
                worked = Worked("failed", ready, None)
                await _teller(key, deliver)("chat.error", ready)
                return
            turn.taken_up = True
            history, _ = await self._load(ready.gem.id, [], events=False)
            worked = await self._write(
                turn,
                key,
                ready,
                history,
                task.text,
                datetime.now(UTC),
                key,
                deliver,
                time_zone=task.time_zone,
                task=task,
            )
        except Exception as exc:
            worked = Worked("failed", f"no reply could be made: {exc}", None)
            await _teller(key, deliver)("chat.error", worked.text)
        finally:
            turn.worked = worked
            self._release(turn, key)

    async def ready(self, gem_id: str) -> Ready | str:
        """The gem and the model to answer with, or why no reply can be made."""
        try:
            gem = await self._gems.get(gem_id)
        except NotFoundError:
            return "unknown gem"
        except ValidationError:
            # As when a newer cortex wrote it.
            return "the gem's config cannot be read"
        name = gem.model or settings.voice_model
        if (why := self.unusable(name)) is not None:
            return why
        return Ready(gem, self._adapter(name), name)

    def _adapter(self, name: ModelName) -> LLM:
        return adapter_for(
            name, openai=self._openai, anthropic=self._anthropic, subq=self._subq
        )

    def unusable(self, name: ModelName) -> str | None:
        """Why no reply can be made with the model: its provider has no key. Or None."""
        if self._adapter(name).configured:
            return None
        return f"no {provider_of(name)} key is set, so {name} cannot be used"

    async def _credit_retry(
        self, turn: ChatTurn, ready: Ready, task: Task, error: Exception
    ) -> Ready | None:
        """Switch only before any output or tool use. Prefer the boss's provider."""
        progress = turn.progress()
        if (
            turn.was_cut
            or progress is None
            or progress.rounds != 1
            or progress.text
            or progress.calls
            or not _credits(error)
        ):
            return None
        boss = task.boss.model or settings.voice_model
        candidates: list[ModelName] = [boss, *(info.name for info in MODELS if info.listed)]
        for name in candidates:
            if provider_of(name) == provider_of(ready.name) or self.unusable(name):
                continue
            key = str(ready.gem.id)
            current = await self._gems.get(key)
            if turn.was_cut or current.model != ready.gem.model:
                return None
            changed = await self._gems.update(key, {"model": name})
            return Ready(changed, self._adapter(name), name)
        return None

    async def _write(
        self,
        turn: ChatTurn,
        key: str,
        ready: Ready,
        history: Stored,
        text: str | None,
        at: datetime,
        gem_id: str,
        deliver: Deliver,
        *,
        time_zone: str | None = None,
        woken_by: Literal["background_result", "event"] = "background_result",
        cause: Cause | None = None,
        task: Task | None = None,
    ) -> Worked:
        """Write one reply from `history`, deliver it, store it, and send its last frame.

        `text` is the user's new message, or None for a reply with no message: then
        `woken_by` says what it tells, and `cause` which ones. For a worker, `text` is
        the `task` its boss sent it. Returns how the reply ended, as a task's is told.
        """
        tell = _teller(gem_id, deliver)
        gem = ready.gem
        late = self._conversations.gem(key).late
        made = await self.next_request(ready, key, history)
        record = made.record
        number = None
        if task is not None:
            # The task's turn is numbered first, so the boss's log can name it: then the
            # turn names the boss's entry, with nothing awaited in between.
            number = self._conversations.log.turn_number(gem.id)
            sent = task.sent(number)
            cause = Cause(gem=str(task.boss.id), call_id=task.call_id, sent=sent)
        conversation = WrittenConversation(
            model=made.model,
            tools=made.tools,
            instructions=joined(made.layers),
            history=made.sent,
            last_mode=history.mode,
            late=late,
            record=record,
            time_told=TimeTold(time_zone, history.last_time),
        )
        turn.begin(conversation)
        ended, failure = await _read(
            conversation,
            text,
            at,
            gem_id,
            deliver,
            woken_by,
            cause,
            by="user" if task is None else "boss",
            number=number,
        )
        try:
            # What the reply added was handed to the gem's log as it was added. The
            # reply's last frame waits until it is stored.
            await self._conversations.stored(gem.id)
        except Exception as exc:
            # The calls left running are in no stored conversation: nothing could take
            # their results.
            late.forget(conversation.left_running)
            said = f"the reply could not be stored: {exc}"
            await tell("chat.error", said)
            return Worked("failed", said, number)
        # From here on their placeholders are stored, so their results have to be taken
        # when they come, whatever fails next.
        if await self._conversations.gone(gem.id):
            # The gem was deleted while its reply was being written. What it added stays
            # in its log, but nothing will tell its calls' results: they are stopped.
            late.forget(conversation.left_running)
        if failure is not None and task is not None and text is not None:
            # The second turn answers the stored task. With no new text it cannot retry.
            retry = await self._credit_retry(turn, ready, task, failure)
            if retry is not None:
                history, _ = await self._load(gem.id, [], events=False)
                retried = await self._write(
                    turn,
                    key,
                    retry,
                    history,
                    None,
                    at,
                    gem_id,
                    deliver,
                    task=task,
                    time_zone=time_zone,
                )
                notice = (
                    f"{provider_of(ready.name)} had insufficient credits for {ready.name}. "
                    f"Switched {gem.name} to {retry.name} ({provider_of(retry.name)}) and "
                    "retried once. Tell the user about the switch and the result.\n"
                )
                return Worked(retried.outcome, notice + retried.text, retried.turn)
        if failure is not None:
            said = f"reply failed: {failure}"
            await tell("chat.error", said)
            return Worked("failed", said, number)
        if ended is None:
            return Worked("cut", "", number)  # its client went, which cuts it
        await tell("chat.done" if ended.type == "done" else "chat.cut", ended.text)
        if ended.type == "done":
            return Worked("done", conversation.said_last, number)
        return Worked("cut", ended.text, number)

    async def next_request(
        self,
        ready: Ready,
        key: str,
        history: Stored,
        *,
        mode: Mode = "chat",
        record: Recording | None = None,
        check_cold: bool = True,
    ) -> NextRequest:
        """What the gem's next request in writing is made with, from `history`.

        Its tools, model and instructions are read as they are now, and written down in
        the gem's log if they changed (`mode` is what the log says of it), and the
        conversation is checked for a cold start, unless `check_cold` is False. A cold
        start is stored before this returns: raises if it cannot be. It is written down
        with `record`, if given.
        """
        gem = ready.gem
        tools = await self.toolbox(gem, key, history.items)
        model = model_for(ready.llm, ready.name, tools.specs, cache_key=str(gem.id))
        # Read for every reply, so a change to it applies from the next message.
        darbar = (await self._darbar.read()).text
        layers = instruction_layers(darbar=darbar, gem=gem, model_needs=model.own_instructions)
        # What happens in the reply is written down in the gem's log. Any change to what
        # its requests are made with is written first: before a reply's turn opens, or
        # before a compaction's request is made, which builds its request here too.
        if record is None:
            record = self._conversations.recording(gem.id, mode)
        changed = record.describe(
            model=ready.name,
            via=lambda: getattr(ready.llm, "via", "api"),
            layers=layers,
            tools=tools.tools,
        )
        # The whole stored conversation is sent to the model, but for two things. Once
        # the cache is gone (a cold start), old long tool results are sent expired (see
        # `cold_start.py`). Once the conversation is compacted, what came before the
        # compaction's line is sent as its summary (see `compaction.py`).
        sent = self._conversations.sent(record, history, changed=changed, check_cold=check_cold)
        if record.started_cold:
            # Stored before the first request that is sent by it.
            await self._conversations.stored(gem.id)
        return NextRequest(model, tools, layers, record, sent)

    async def toolbox(self, gem: GemConfig, key: str, history: Sequence[Item]) -> Toolbox:
        """The tools the gem's next request is offered, in the conversation `history`.

        Read for every reply, so a connection opened or closed to the gem applies from
        the next message. Nothing is written down.
        """
        late = self._conversations.gem(key).late
        # A worker may use the connections its boss may use, as they are now.
        whose = gem.id if gem.boss is None else ObjectId(gem.boss)
        connected = [] if self._connections is None else await self._connections.tools_for(whose)
        # A worker has no watches and no workers.
        if self._watches is not None and gem.boss is None:
            connected = [*connected, *self._watches.tools_for(gem.id)]
        if self._workers is not None:
            connected = [*connected, *self._workers.tools_for(gem)]
        # On an OpenAI model a search is OpenAI's own first (see `tools.py`).
        native = self._openai if is_openai(gem.model or settings.voice_model) else None
        return gem_toolbox(gem.tools, self._search, late.tool, history, connected, native)

    def _release(self, turn: ChatTurn, key: str) -> None:
        """A reply is stored and its last frame sent: free the gem's slot.

        Whoever asked is told the gem settled only if the turn was taken up: one refused
        before that, as for a gem that is not there or a model with no key, stored
        nothing.
        """
        turn.over.set()
        kept = self._conversations.gem(key)
        if kept.writer is turn:
            kept.writer = None
        # Results that came in while it was written are told now.
        self._tell_when_quiet(key)
        if turn.taken_up:
            self._conversations.settled(key, "reply")
        self._conversations.let_go(key)

    def joined(self, deliver: Deliver) -> None:
        """A client has come: `deliver` is the function its frames are sent with.

        A reply an event wakes a gem with is sent to it, until it goes (`left`).
        """
        self._open.append(deliver)

    def left(self, deliver: Deliver) -> None:
        """A client has gone: `deliver` is the function its frames were sent with.

        Nothing more is written for it. A reply nobody asked for that is being written
        for it is cut, as its replies to messages are cut by whoever holds them, and
        later results for the gems it wrote to are only stored until someone writes again.
        """
        # By equality: a bound method is a new object each time it is read.
        self._open = [client for client in self._open if client != deliver]
        for key, (_, client) in list(self._latest.items()):
            if client is deliver:
                del self._latest[key]
        for kept in self._conversations.kept():
            turn = kept.writer
            if isinstance(turn, ChatTurn) and turn.unasked_for is deliver:
                turn.cut()

    def _tell_when_quiet(self, key: str) -> None:
        """If results or events wait and no reply is being written to the gem, tell them.

        Whether the gem is quiet and the taking of its slot are done with no `await`
        between them, so a message that arrives at that instant waits for this reply.
        """
        kept = self._conversations.find(key)
        if kept is None or not (kept.late.ready or kept.events.ready):
            return
        if kept.writer is not None or kept.call is not None:
            return
        turn = ChatTurn()
        kept.writer = turn
        turn.task = asyncio.create_task(self._tell(turn, key))

    async def _tell(self, turn: ChatTurn, key: str) -> None:
        """Add the waiting results and events to the stored conversation, then have the
        gem tell them.

        The reply has no new message. It goes to the client of the latest message to the
        gem, if that client is still there. If it is not, results alone are only stored:
        the gem's instructions tell it to bring them up when it next answers. An event
        wakes the gem whoever is there: its reply goes to every client that is open, and
        is written and stored all the same with none. No client that goes cuts it.
        """
        kept = self._conversations.gem(key)
        # The client the reply is for, once `chat.result` has reached it: it is then owed
        # a last frame. `gem_id` is the gem's id as that client spelled it.
        owed: Deliver | None = None
        gem_id = key
        try:
            if turn.was_cut:
                return  # a message came first: the results wait until it is answered
            # Taken at once, so that whatever happens next they are not taken again.
            results = kept.late.take()
            if not await self._gems.exists(key):
                # The gem was deleted: nothing is told to it any more.
                kept.events.take()
                return
            gem_oid = ObjectId(key)
            turn.taken_up = True
            history, events = await self._load(gem_oid, results, events=True)
            if await self._conversations.gone(gem_oid):
                return  # deleted while they were stored
            latest = self._latest.get(key)
            if events:
                # An event wakes the gem whoever is there: its reply goes to every client
                # open now (the latest to write to the gem among them), and is not cut by
                # one going. With none, it goes to nobody, and is stored all the same.
                clients = list(self._open)
                if latest is not None:
                    gem_id = latest[0]
                    if all(client is not latest[1] for client in clients):
                        clients.append(latest[1])
                deliver = _to_all(clients)
            elif latest is None:
                return  # nobody is there to read a reply: the results are only stored
            else:
                gem_id, deliver = latest
                # Noted with no `await` since the client was read, so that if it goes
                # from here on, `left` finds this reply and cuts it.
                turn.unasked_for = deliver
            ready = await self.ready(key)
            if isinstance(ready, str) or turn.was_cut:
                # No reply can be made, or a message came first (or the client went): the
                # results and events are stored, and the gem's instructions tell it to
                # bring them up when it answers.
                return
            try:
                for late in results:
                    text = shown(late.call) or ""
                    await deliver(ChatEvent(type="chat.result", gem=gem_id, text=text))
                for event in events:
                    await deliver(ChatEvent(type="chat.event", gem=gem_id, text=event.line))
            except Exception:
                return  # the client has gone: the results stay stored, untold
            owed = deliver
            await self._write(
                turn,
                key,
                ready,
                history,
                None,
                datetime.now(UTC),
                gem_id,
                deliver,
                woken_by="event" if events else "background_result",
                cause=Cause(
                    events=tuple(event.seq for event in events),
                    calls=tuple(late.call.call_id for late in results),
                ),
            )
        except Exception as exc:
            # As when the store is out of reach. A result taken and not stored is lost:
            # its placeholder is closed as lost before the next reply. Events not taken
            # yet wait in the log, to be read back when the conversation is next read:
            # left here, they would start another reply at once, and fail again. A
            # client sent `chat.result` is owed a last frame: `_write` sends one only
            # once nothing after it can fail.
            if kept.events.ready:
                kept.events.take()
                kept.events.lost()
            if owed is not None:
                await _teller(gem_id, owed)("chat.error", f"no reply could be made: {exc}")
        finally:
            self._release(turn, key)

    async def _load(
        self, gem_id: ObjectId, results: list[LateResult], *, events: bool
    ) -> tuple[Stored, list[PendingEvent]]:
        """The gem's conversation as stored, with the late results taken added after it.

        With `events`, the events waiting are taken and added after the results, and
        returned. They are added in writing: after a call, a line says so first. Events
        that could not be stored wait in the log, and are read again from it the next
        time the conversation is read.
        """
        history = await self._conversations.load(gem_id, told=results)
        kept = self._conversations.gem(str(gem_id))
        taken = kept.events.take() if events else []
        added = [*told(results), *told_events(taken)]
        if added:
            added = [*mode_line("chat", history.mode), *added]
        try:
            return await self._conversations.add(gem_id, history, added, "chat"), taken
        except BaseException:
            if taken:
                kept.events.lost()
            raise


# Why a message to a gem is refused: a call holds it, or it is a worker.
_IN_A_CALL = "the gem is in a call"
_A_WORKER = "a worker takes tasks only from its gem"


def _teller(
    gem_id: str, deliver: Deliver
) -> Callable[[Literal["chat.done", "chat.cut", "chat.error"], str], Awaitable[None]]:
    async def tell(type_: Literal["chat.done", "chat.cut", "chat.error"], said: str) -> None:
        # The last frame of a reply. A client that has gone is not told.
        with contextlib.suppress(Exception):
            await deliver(ChatEvent(type=type_, gem=gem_id, text=said))

    return tell


def _to_all(clients: Sequence[Deliver]) -> Deliver:
    """Send frames to each of `clients` for as long as it is there, and then to nobody.

    The clients are those open when the reply begins. A reply sent so is not ended by a
    client going, nor by every one of them going: it is written and stored all the same.
    """
    clients = list(clients)

    async def send(event: ChatEvent) -> None:
        for deliver in clients:
            with contextlib.suppress(Exception):
                await deliver(event)

    return send


def _credits(error: Exception) -> bool:
    """A provider's billing refusal. Ordinary rate limits do not qualify."""
    if getattr(error, "status_code", None) == 402:
        return True
    message = str(error).lower()
    return any(
        reason in message
        for reason in (
            "credit balance is too low",
            "insufficient credits",
            "insufficient_credits",
            "insufficient_quota",
            "billing_hard_limit_reached",
            "out of credits",
        )
    )


async def _read(
    conversation: WrittenConversation,
    text: str | None,
    at: datetime,
    gem_id: str,
    deliver: Deliver,
    woken_by: Literal["background_result", "event"] = "background_result",
    cause: Cause | None = None,
    *,
    by: Literal["user", "boss"] = "user",
    number: int | None = None,
) -> tuple[WrittenEvent | None, Exception | None]:
    """Deliver one reply as it is written. Return the event that ended it, or its failure.

    A client that has gone ends the reading, which cuts the reply where it was, and
    then nothing ended it that can be told.
    """
    try:
        async with contextlib.aclosing(
            conversation.send(text, at=at, woken_by=woken_by, cause=cause, by=by, number=number)
        ) as stream:
            async for event in stream:
                if event.type in ("done", "cut"):
                    return event, None
                type_ = "chat.text" if event.type == "text" else "chat.tool"
                try:
                    await deliver(ChatEvent(type=type_, gem=gem_id, text=event.text))
                except Exception:
                    return None, None
    except Exception as exc:
        return None, exc
    return None, None
