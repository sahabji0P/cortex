"""
Written entity: a conversation with a gem in writing.

One message in, one reply out. The reply is made by the same loop as a call's (see
`loop.py`) and delivered as text: each piece reaches the reader as an event of the
stream `send` returns. A reply can also be written with no new message, as when a late
search result is to be told, or an event that came in.

A conversation is given the history to start from. Each thing it adds to it (the user's
message, the reply as it was delivered, its tool calls with their results) it hands to
the gem's log at that moment, to be remembered (see `gem_log.py`), and keeps in `added`.
Seeing that it is stored before the reply's last frame is the caller's job. Chat makes
one of these for every message, from what is stored (see `chat_ent.py`).

The history follows the same rules as a call's (see `history.py`). In writing, what was
delivered is what the reader was handed, and the reply runs at most one piece of text
ahead of them. A reply that does not finish, because it was cut, the reader stopped
part-way (closed the stream, or was cancelled), or it failed, leaves the text the reader
was handed, ending in "…".

A tool call still running at a cut is not stopped, as in a call. It is left to the
conversation's `LateResults`, given by the caller, which holds it until its result is
told: telling it is the caller's job (see `late_results.py`). Its result in the history
is the placeholder, and the calls this conversation left running are in `left_running`.

A reply can also be stopped (`stop`), as a worker's boss stops its task: it is cut, and
its tool calls still running are stopped with it. Each is given `STOPPED` as its result,
so nothing is left running and nothing is promised.

How far the reply being written has got can be looked at while it runs (`progress`), as
a worker's boss looks at its task: how many requests it has sent the model, the text the
reader has been handed so far, whether the current request has written any yet, and its
tool calls. Looking changes nothing.
"""

import asyncio
import time
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from app.entities.gem_log import Cause, Recording, TurnRecord
from app.entities.history import (
    Added,
    Mode,
    TimeTold,
    added_reply,
    mode_line,
    of_turn,
    said,
    time_due,
    time_line,
)
from app.entities.late_results import LateResults
from app.entities.loop import CUT_MARK, Reply, RoundInput, ToolCall, run_reply
from app.entities.model import Item, Model, Thinking, is_reasoning, without_reasoning
from app.entities.model_recovery import ModelPlan
from app.entities.tools import Toolbox
from app.entities.worker_roster import RosterNote

__all__ = ["STOPPED", "CallSeen", "Progress", "WrittenConversation", "WrittenEvent"]

# The result of a tool call stopped with its reply (`WrittenConversation.stop`). THE
# OWNER HAS NOT RULED ON THIS WORDING.
STOPPED = "Stopped before it finished: the task was stopped."


@dataclass(frozen=True, slots=True)
class WrittenEvent:
    """One thing that happens in a written reply.

    - `text`       the next piece of the reply's text
    - `tool.call`  a tool call is being made (what it does in `text`, such as a query)
    - `done`       the reply is complete. `text` is the whole reply
    - `cut`        the reply was cut off. `text` is what is kept of it: ending in "…" if
                   it was cut mid-text, whole if it was cut while a tool ran (the tool
                   carries on), and just "…" if nothing is kept

    The text of `done` and `cut` is the reply's stretches of text, as the history keeps
    them, joined by a space.
    """

    type: Literal["text", "tool.call", "done", "cut"]
    text: str = ""


@dataclass(frozen=True, slots=True)
class CallSeen:
    """One tool call of a reply, as it stands when the reply is looked at."""

    name: str
    arguments: str
    # How many seconds it has run, while it still runs. None once it has ended.
    running: float | None


@dataclass(frozen=True, slots=True)
class Progress:
    """How far a reply has got, as it stands when it is looked at.

    `rounds` is how many requests it has sent the model. `text` is all the text the
    reader has been handed, a blank line between stretches that a tool call parts.
    `writing` is whether the latest request has written any of it: until it has, the
    model is thinking. `calls` are its tool calls, in the order they were made.
    """

    rounds: int
    text: str
    writing: bool
    calls: tuple[CallSeen, ...]


class _Passage:
    """One stretch of a written reply: its text, and how much of it the reader has."""

    def __init__(self) -> None:
        self.text = ""
        self.handed = 0  # how many characters of it the reader has been handed
        self.ended = False  # whether more text can join it

    def delivered(self, at: float) -> tuple[str, bool]:
        # Time plays no part in writing: what the reader was handed is delivered.
        return self.text[: self.handed].strip(), self.ended and self.handed == len(self.text)


# One event for the reader, the passage its text belongs to, and what to tell once the
# reader has it. None ends the stream.
type _Handed = tuple[WrittenEvent, _Passage | None, asyncio.Future[None] | None] | None


class _Page:
    """The surface a written reply is delivered on.

    Each piece of text waits for the reader to take the one before it, and a passage
    is only ended once the reader has all of it. So nothing is sent back to the model,
    or followed by a tool call, before the reader has it.
    """

    def __init__(self, out: asyncio.Queue[_Handed]) -> None:
        self._out = out
        self._passage: _Passage | None = None
        self._taken: asyncio.Future[None] | None = None

    async def say(self, text: str) -> _Passage:
        await self._handed_over()
        if self._passage is None or self._passage.ended:
            self._passage = _Passage()
        self._passage.text += text
        self._taken = asyncio.get_running_loop().create_future()
        self._out.put_nowait((WrittenEvent("text", text), self._passage, self._taken))
        return self._passage

    async def end_part(self) -> None:
        if self._passage is not None:
            self._passage.ended = True
        await self._handed_over()

    async def finish(self) -> None:
        await self.end_part()

    async def stop(self) -> None:
        pass  # nothing is held

    async def _handed_over(self) -> None:
        """Wait until the reader has taken everything said so far."""
        if self._taken is not None:
            await self._taken


class WrittenConversation:
    """One written conversation with a gem: send a message, read the reply as it is written."""

    def __init__(
        self,
        *,
        model: Model | ModelPlan,
        tools: Toolbox,
        instructions: str = "",
        late: LateResults,
        history: Sequence[Item] = (),
        last_mode: Mode = "chat",
        record: Recording | None = None,
        time_told: TimeTold | None = None,
        roster: RosterNote | None = None,
        thinking: Thinking | None = None,
    ) -> None:
        # `model` has to be told of exactly the tools in `tools`, and `instructions` are
        # the whole instructions, with what the model needs already in them. `late` holds
        # the calls of this conversation that outlive their replies, those of earlier
        # replies included. `last_mode` is the mode of the last item of `history`, "chat"
        # if it is empty. `thinking` is how much the gem asks to think, kept for the
        # conversation as its model is.
        self._model = model
        self._tools = tools
        self._instructions = instructions
        self._late = late
        self._history: list[Item] = list(history)
        # Everything added to the history since the conversation was made, in order.
        self.added: list[Added] = []
        # The tool calls left running at a cut, in order. Each has the placeholder as its
        # result in the history, and is held by `late` until its result is told.
        self.left_running: list[ToolCall] = []
        # Where what happens is written down (see `gem_log.py`). Left out, nothing is.
        self._record = Recording() if record is None else record
        # The user's time zone and when the time was last given, for the line that gives
        # it before a message (see `history.py`). Left out, no such line is written.
        self._time = time_told
        self._roster = roster
        # How much the gem asks to think, read when the conversation is made.
        self._thinking: Thinking | None = thinking
        # After a call, a line says the conversation is written from here on. It is
        # stored with the first item that follows it (see `history.py`).
        for added in mode_line("chat", last_mode):
            self._add(added)
        self._writing = False
        self._cut = False
        # Whether the reply's tool calls are stopped with it, when it is cut (`stop`).
        self._stopping = False
        self._out: asyncio.Queue[_Handed] | None = None
        # Settling the latest reply into the history. Kept so the task is not lost if
        # the reader that started it is cancelled while it runs.
        self._settling: asyncio.Task[WrittenEvent] | None = None
        # How far the latest reply has got (`progress`).
        self._reply: Reply | None = None
        self._rounds = 0
        self._text = ""
        # Whether the latest request has written any text yet.
        self._wrote = False

    async def send(
        self,
        text: str | None,
        *,
        at: datetime | None = None,
        woken_by: Literal["background_result", "event"] = "background_result",
        cause: Cause | None = None,
        by: Literal["user", "boss"] = "user",
        number: int | None = None,
    ) -> AsyncGenerator[WrittenEvent]:
        """Send a message and yield its reply as it is written, ending with `done` or `cut`.

        With `text` None, no message is sent: the reply is written from the history as it
        stands, as when a late search result is to be told, or an event. `woken_by` says
        which, and `cause` which ones, for the gem's log.

        A message is the user's, or for a worker a task from its `boss`: then `cause`
        names the boss's call, and `number` is its turn's number, taken before.

        The message joins the history as it is sent, after a line that gives the time
        if one is due. `at` is when it was sent, if not now. Nothing happens until the
        stream is read. One reply at a time: reading a second stream while a reply is
        being written raises `RuntimeError`. A reply that fails raises its failure,
        after the text that was delivered, once it is settled.

        To stop a reply part-way, call `cut`, and the stream ends with `cut`. Closing
        the stream (as with `contextlib.aclosing`) or cancelling its reader stops it the
        same way, without the event. Only then is the reply settled into the history: a
        stream left open holds it. A reply is settled before `done` or `cut` is yielded,
        so the next message can be sent as soon as either is seen.
        """
        if self._writing:
            raise RuntimeError("a reply is still being written")
        self._writing = True
        if text is not None and self._time is not None:
            at = at or datetime.now(UTC)
            if time_due(self._time, at):
                self._add(time_line(self._time.zone, at))
                self._time = TimeTold(self._time.zone, at)
        # A reply with no message is written to tell a late result, or an event.
        if by == "boss":
            turn = self._record.turn("boss", cause, number=number)
        elif text is None:
            turn = self._record.turn(woken_by, cause)
        else:
            turn = self._record.turn("user")
        if text is not None:
            # Final as it stands, so it joins the history now, whatever the reply does.
            self._add(said(text, at, turn.number, source=by))
        out: asyncio.Queue[_Handed] = asyncio.Queue()
        self._out = out
        reply = Reply(_Page(out))
        self._reply, self._rounds, self._text, self._wrote = reply, 0, "", False
        # A reply cut before it began is not begun at all: the model is not asked.
        producing = None if self._cut else asyncio.create_task(self._produce(reply, out, turn))
        try:
            while not self._cut and (handed := await out.get()) is not None:
                event, passage, taken = handed
                if passage is not None:
                    passage.handed += len(event.text)
                if event.type == "text":
                    # Before the model is told the reader has it: the next round then
                    # starts after it.
                    self._handed(event.text)
                if taken is not None:
                    taken.set_result(None)
                yield event
            if producing is not None and not self._cut:
                await producing
        finally:
            # Settled in a task of its own, and only waited for here. A reader that is
            # cancelled again while it waits then cannot leave the reply out of the
            # history, or its tool calls without a result. The next message is accepted
            # once that task is done, not before.
            self._settling = asyncio.create_task(self._settle(reply, producing, turn))
            ended = await asyncio.shield(self._settling)
        yield ended

    @property
    def said_last(self) -> str:
        """The last stretch of text the reply left in the history, or "" if it left none.

        For a worker, its answer: what it said last.
        """
        return next(
            (
                str(added.item["content"])
                for added in reversed(self.added)
                if "role" in added.item and added.item["role"] == "assistant"
            ),
            "",
        )

    def progress(self) -> Progress:
        """How far the latest reply has got, as it stands now. Changes nothing."""
        calls = () if self._reply is None else self._reply.calls()
        now = time.monotonic()
        return Progress(
            rounds=self._rounds,
            text=self._text,
            writing=self._wrote,
            calls=tuple(
                CallSeen(
                    call.name,
                    call.arguments,
                    None
                    if call.running is None or call.running.done() or call.started is None
                    else now - call.started,
                )
                for call in calls
            ),
        )

    def cut(self) -> None:
        """Cut the reply being written off where the reader is, as a new message does.

        Its stream ends with `cut`. Called before `send`, the next reply is cut before
        it begins: nothing is kept of it, and the model is not asked for it.
        """
        self._cut = True
        if self._out is not None:
            self._out.put_nowait(None)  # wakes the reader, if it is waiting for text

    def stop(self) -> None:
        """Cut the reply being written, as `cut` does, and stop its tool calls still running.

        Each such call's result is `STOPPED`: none is left running in the background.
        Called before `send`, the next reply is cut before it begins, as with `cut`.
        """
        self._stopping = True
        self.cut()

    async def _produce(self, reply: Reply, out: asyncio.Queue[_Handed], turn: TurnRecord) -> None:
        # Reasoning lives for the reply that made it: an earlier one is never sent again.
        self._history = without_reasoning(self._history)
        try:
            if self._roster is not None and (note := await self._roster(self._history, ())):
                self._add(note)
            await run_reply(
                reply,
                self._model,
                self._tools,
                instructions=self._instructions,
                next_round=lambda: self._next_round(reply, turn),
                # The page hands each piece of text to the reader itself.
                said=lambda text: None,
                show=lambda text: out.put_nowait((WrittenEvent("tool.call", text), None, None)),
                record=turn,
            )
        except Exception as exc:
            turn.failed(exc)
            raise
        finally:
            out.put_nowait(None)

    def _next_round(self, reply: Reply, turn: TurnRecord) -> RoundInput:
        # What the reply has produced so far is final now: the model is about to be
        # sent it. So it joins the history here, before the request that carries it.
        # Each of its calls has its result by now: settling one says what that stands for.
        for call in reply.calls():
            self._late.settle(call)
        self._keep(reply, reply.send_back(), turn)
        self._rounds += 1
        self._wrote = False
        # As in a call: the gem's own thinking level, and a little more while a tool call
        # has no result in the history yet. Whether writing wants more is not settled.
        return RoundInput(list(self._history), think=self._late.pending, level=self._thinking)

    async def _settle(
        self, reply: Reply, producing: asyncio.Task[None] | None, turn: TurnRecord
    ) -> WrittenEvent:
        """Stop the reply, then move it into the history as delivered.

        A tool call still running is left running, with the placeholder as its result.
        Return the event that ends the reply's stream, if it is not a failure.
        """
        try:
            if producing is not None:
                producing.cancel()
                await asyncio.gather(producing, return_exceptions=True)
            if self._stopping:
                await _stopped(reply.calls())
            for call in reply.calls():
                if self._late.settle(call):
                    self.left_running.append(call)
                    turn.backgrounded(call)
            delivered = reply.delivered(0.0)
            whole = reply.finished and delivered.kept is None
            self._keep(reply, delivered.items, turn)
            turn.closed(finished=reply.finished, kept=delivered.kept)
            kept = " ".join(delivered.texts)
            if whole:
                return WrittenEvent("done", kept)
            # The history keeps only what was written, as a call keeps only what was
            # heard: a reply cut before any of it was sent leaves nothing there, and
            # one cut while a tool ran keeps the text before it whole. The event still
            # says something was cut.
            return WrittenEvent("cut", kept or CUT_MARK)
        finally:
            # Said once: this only speaks if settling itself was stopped part-way.
            turn.closed(finished=False, kept=None)
            self._out = None
            self._cut = False
            self._stopping = False
            self._writing = False

    def _handed(self, text: str) -> None:
        """The reader has been handed a piece of the reply's text."""
        if not self._wrote and self._text:
            # The first of a request that follows a tool call: a new stretch.
            self._text += "\n\n"
        self._text += text
        self._wrote = True

    def _keep(self, reply: Reply, items: list[Item], turn: TurnRecord) -> None:
        """Add what a reply leaves in the history: these items, final as they stand."""
        for added in of_turn(added_reply(items, reply.calls(), datetime.now(UTC)), turn.number):
            self._add(added)

    def _add(self, added: Added) -> None:
        """Add an item to the history, where it is final, and have the gem remember it."""
        self._history.append(added.item)
        if is_reasoning(added.item):
            # Reasoning lives only as long as the reply: it is sent back in its next
            # round, and never remembered as something the gem said.
            return
        self.added.append(added)
        self._record.remember(added)


async def _stopped(calls: Sequence[ToolCall]) -> None:
    """Stop the calls still running, and give each one stopped `STOPPED` as its result.

    One that finished in that same instant keeps its own result.
    """
    running = [
        call.running
        for call in calls
        if call.output is None and call.running is not None and not call.running.done()
    ]
    for task in running:
        task.cancel()
    await asyncio.gather(*running, return_exceptions=True)
    for call in calls:
        if call.output is None and call.running is not None and call.running.cancelled():
            call.output = STOPPED
