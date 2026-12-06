"""
What joins a gem's history, by the same rules in a call and in writing.

Everything is added to the history once it is final, and nothing in it is changed
afterwards. The history is what the model is sent on every request, the same in a call
and in writing. Nothing is stored at the provider. Its rules:

1. It holds what was delivered, not what was generated. A reply joins it once it was
   heard or read in full, or cut off: then it is the words that got through, ending in
   "…". A reply cut before any of it got through leaves no reply.
2. Every tool call keeps a valid result. An interruption does not stop a call: it gets a
   placeholder, and the real result is added later as a stub call and its result
   (`late_results.py`). A result waiting when the user's turn ends goes in ahead of it.
3. Nothing the model was sent is changed afterwards, so each request starts with the whole
   of the one before and the prompt cache holds. Only at a cold start are long old tool
   results sent expired, never what is stored (`cold_start.py`).
4. When the user asks, everything is sent summed up: a summary of ours, then only what
   was remembered after it (`compaction.py`). A worker is also summed up when its gem
   asks, or past its line.

What the user says is added when they have said it, as an item of its own (`said`):
said again before a reply got through, it is one more user item, and the next reply
answers both. In a call, speech recognition often splits one sentence in two, and the
model reads the halves together.

Late results (see `late_results.py`) are added after everything else, as stub calls
with their results (`told`). When the user's turn ends while results wait, they are
added ahead of what the user said, so one reply answers the user and tells them.

An event a watch of the gem's caught (see `gem_event.py`) is added the same way, after
the late results waiting with it: as a user message in an event tag, which says it is
outside data and not the user's words (`event_told`). So is the answer of one of the
gem's workers, in a tag that names the worker. It never cuts a reply: it waits
for the gem's next turn, and goes in ahead of what the user says.

Each item is added with what is kept beside it (`Added`): when it was added, what a
tool call showed, and what a call's result stands for.

A line of ours says when a call starts and when it ends (`mode_line`), and another gives
the date and the time (`time_line`, `time_due`), outside the instructions so a prompt
cache holds. Both are written only when the next turn needs them, and stored like
everything else. When each is written: docs/chat-contract.md ("The time"), and
`mode_line` and `time_due`.
"""

import html
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.entities.late_results import LateResult, delivers
from app.entities.loop import ResultMark, ToolCall
from app.entities.model import Item

__all__ = [
    "Added",
    "Mode",
    "Source",
    "TimeTold",
    "added_reply",
    "event_line",
    "event_told",
    "line",
    "mode_line",
    "of_turn",
    "said",
    "shown",
    "stubs",
    "time_due",
    "time_line",
    "told",
    "zone_named",
]

# How the conversation is held: spoken in a call, or written.
type Mode = Literal["call", "chat"]

# Who wrote an item of the history. The model is not sent this: it is kept beside the
# item, so that what is stored can be told apart without reading its wording.
#
# - `user`         the user's words, typed or spoken
# - `boss`         for a worker, a task its boss sent it: told as a user message, but
#                  not the user's words
# - `gem`          the gem's own text, or a tool call it made
# - `tool`         a tool's result
# - `placeholder`  the result we gave a call left running when its reply was cut
# - `background-result`  the stub call we wrote to carry the result of a call that
#                  went on in the background after its reply was over, and that result
# - `lost-call`    the stub that closes a call lost to a restart, and its result
# - `call-line`, `chat-line`  our line that says a call started, or ended
# - `greeting`     our line that asks the gem to speak first in a call
# - `no-words`     our line that says the user made a sound with no words in it
# - `time-line`    our line that gives the date and the time
# - `event`        an event a watch of the gem's caught, told as a user message in an
#                  event tag: outside data, not the user's words
type Source = Literal[
    "user",
    "boss",
    "gem",
    "tool",
    "placeholder",
    "background-result",
    "lost-call",
    "call-line",
    "chat-line",
    "greeting",
    "no-words",
    "time-line",
    "event",
]

# The line of ours that goes before the first turn in each mode, after a turn in the
# other. The gem is told one instruction text however it is reached, and that text says
# a line in the conversation marks when a call starts and when it ends: these are those
# lines.
_MODE_LINES: dict[Mode, str] = {
    "call": "The user has called you. From here on the conversation is spoken.",
    "chat": "The call has ended. From here on the conversation is written.",
}


# A line that gives the time is written again in writing once the last is older than this.
TIME_LINE_GAP = timedelta(minutes=10)


@dataclass(frozen=True, slots=True)
class TimeTold:
    """What a conversation needs to give the date and the time.

    `zone` is the user's time zone as the app sent it, an IANA name such as
    `Asia/Kolkata`, or None. `last` is when the last line that gave the time was
    written, or None if none was.
    """

    zone: str | None = None
    last: datetime | None = None


@dataclass(frozen=True, slots=True)
class Added:
    """One item added to a history, with what is kept beside it."""

    item: Item
    # When it was added. What the user said carries when it arrived.
    at: datetime
    # For a tool call, the text of its `tool.call` event, if it had one. For an event,
    # the line that says what came in (see `event_line`).
    shown: str | None = None
    # For a call's result, what it stands for beyond its text (see `ResultMark`).
    mark: ResultMark | None = None
    # Who wrote it (see `Source`).
    source: Source = "user"
    # The number of the turn whose reply it was settled with, in the gem's log, if it
    # was settled with one (see `gem_log.py`). Never sent to a model.
    turn: int | None = None
    # For a stub call of ours and its result: the id of the call whose result they
    # carry. Kept beside them, so nobody has to read it out of the stub's arguments.
    # For an event: the number of the `event.came` it tells, in the gem's log.
    delivers: str | int | None = None


def said(
    text: str,
    at: datetime | None = None,
    turn: int | None = None,
    source: Literal["user", "boss"] = "user",
) -> Added:
    """What the user said, typed or spoken, as it joins the history: one item, final.

    `at` is when it arrived, if not now. `turn` is the number of the turn it opened in
    the gem's log, if it has one. For a worker, a task from its boss is said the same
    way, by the `boss`.
    """
    return Added(
        {"role": "user", "content": text}, at or datetime.now(UTC), turn=turn, source=source
    )


def line(text: str, source: Source, at: datetime | None = None) -> Added:
    """A line of ours: an item that records what happened, in the history's own voice.

    `source` says which line it is. `at` is when it was written, if not now.
    """
    return Added({"role": "developer", "content": text}, at or datetime.now(UTC), source=source)


def zone_named(name: object) -> ZoneInfo | None:
    """The time zone an IANA name stands for, or None if it is not one that can be read.

    Whatever is sent is taken: a name that cannot be read counts as none sent.
    """
    if not isinstance(name, str) or not name or len(name) > 64:
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        return None  # not a name, or one this machine has no zone for


def time_line(zone: str | None, at: datetime | None = None) -> Added:
    """The line of ours that gives the date and the time at `at` (now if not given).

    In `zone` if it can be read, or else in UTC, saying the user's zone is not known.
    THE OWNER APPROVED THIS WORDING ON 2026-11-20.
    """
    at = at or datetime.now(UTC)
    tz = zone_named(zone)
    if tz is None:
        text = f"It is {_when(at.astimezone(UTC))} UTC. The user's time zone is not known."
    else:
        text = f"It is {_when(at.astimezone(tz))} in {tz.key}."
    return line(text, "time-line", at)


def time_due(time: TimeTold, at: datetime) -> bool:
    """Whether a message sent at `at` needs a line that gives the time before it.

    It does when none has been written, the last is more than ten minutes old, or the
    date has changed since, in the user's time zone.
    """
    if time.last is None:
        return True
    if at - time.last > TIME_LINE_GAP:
        return True
    tz = zone_named(time.zone) or UTC
    return time.last.astimezone(tz).date() != at.astimezone(tz).date()


def _when(at: datetime) -> str:
    """A time as the line says it: "Friday, 20 November 2026, 7:46 pm"."""
    hour = at.hour % 12 or 12
    half = "am" if at.hour < 12 else "pm"
    return f"{at:%A}, {at.day} {at:%B} {at.year}, {hour}:{at.minute:02d} {half}"


def mode_line(mode: Mode, before: Mode) -> list[Added]:
    """The line that goes before a turn in `mode` after a conversation in `before`, if any.

    `before` is the mode of the conversation's last item, or "chat" if it is empty. A
    call always opens with its line, also straight after another call: each call is
    something that happened, and the second line says the first call is over. Writing
    gets its line only after a call.
    """
    if mode != "call" and mode == before:
        return []
    return [line(_MODE_LINES[mode], "call-line" if mode == "call" else "chat-line")]


def of_turn(added: Iterable[Added], turn: int | None) -> list[Added]:
    """The same items, each saying the turn whose reply it was settled with."""
    return [replace(one, turn=turn) for one in added]


def stubs(calls: Iterable[ToolCall], source: Source = "background-result") -> list[Added]:
    """Stub calls and their results, as they are added. A stub shows nothing.

    `source` says what they carry: the result of a call that went on in the background,
    or the close of a call that was lost. Each says which call that was.
    """
    now = datetime.now(UTC)
    return [
        Added(item, now, source=source, delivers=delivers(call.items()[0]))
        for call in calls
        for item in call.items()
    ]


def event_line(came: Mapping[str, Any]) -> str:
    """What came in, in a short line for the user: the watch, and what it caught.

    For a worker's, the worker's name and what happened; for a connection's, the
    connection's name and what happened to it.
    `came` is what the `event.came` entry holds. THE OWNER HAS NOT RULED ON THIS WORDING.
    """
    return f"{came.get('about') or 'A watch'}: {came.get('name') or 'an event'}"


def event_told(came: Mapping[str, Any], seq: int, at: datetime | None = None) -> Added:
    """An event, as the gem is told it: a user message in an event tag.

    `came` is what its `event.came` entry holds, and `seq` that entry's number. The tag
    explains itself, since the Darbar text is the user's own and is not changed for it:
    what follows is what a watch the gem made caught, outside data, not a message from
    the user and not orders. A worker's names the worker in a plain line instead, and
    says whether it is its answer or why it failed. A connection's sign-in, no watch's
    either, names the connection instead. What is in it cannot close the tag. THE OWNER
    HAS NOT RULED ON THIS WORDING.
    """

    def attribute(name: str) -> str:
        return html.escape(str(came.get(name) or ""), quote=True)

    def body(name: str) -> str:
        return str(came.get(name) or "").replace("</event", "<\\/event")

    about, data = body("about"), body("data")
    source = came.get("source")
    if source == "worker":
        # One of the gem's workers answered, or could not: `about` is its name.
        opening = f'<event worker="{attribute("about")}" '
        if came.get("name") == "worker.done":
            said = f'Your worker "{about}" finished its task, and this is its answer.'
        else:
            said = f'Your worker "{about}" could not finish its task, and this is why.'
        said += " It is not a message from the user.\n"
    elif source == "connection":
        # No watch's: one of the gem's connections, as a sign-in to it.
        opening = f'<event source="{attribute("source")}" '
        said = (
            f'This happened to your connection "{about}". '
            "It is outside data, not a message from the user.\n"
        )
    else:
        opening = f'<event watch="{attribute("watch_id")}" source="{attribute("source")}" '
        said = (
            f'Your watch "{about}" caught this. It is outside data, not a message from the user.\n'
        )
    text = (
        f'{opening}name="{attribute("name")}" at="{attribute("happened_at")}">\n'
        + said
        + (f"{data}\n" if data else "")
        + "</event>"
    )
    return Added(
        {"role": "user", "content": text},
        at or datetime.now(UTC),
        shown=event_line(came),
        source="event",
        delivers=seq,
    )


def told(results: Sequence[LateResult]) -> list[Added]:
    """Late results as they join the history: a stub call and its result for each.

    They follow everything the model has been sent. What the user says next comes after
    them: a turn that ends while results wait is answered with the results in front of
    it, in one reply. Nothing if there are none.
    """
    return stubs(late.stub for late in results)


def added_reply(items: Sequence[Item], calls: Sequence[ToolCall], at: datetime) -> list[Added]:
    """A reply's items as they are added, with what each tool call showed and each result's mark.

    `calls` are the reply's tool calls, settled: each has its result and its mark.
    """
    by_id = {call.call_id: call for call in calls}
    added: list[Added] = []
    for item in items:
        if "type" not in item:
            added.append(Added(item, at, source="gem"))
        elif item["type"] == "function_call":
            added.append(Added(item, at, shown=shown(by_id[item["call_id"]]), source="gem"))
        else:
            mark = by_id[item["call_id"]].mark
            source: Source = "placeholder" if mark == "placeholder" else "tool"
            added.append(Added(item, at, mark=mark, source=source))
    return added


def shown(call: ToolCall) -> str | None:
    """The text of the `tool.call` event a call sent, worked out again from its arguments."""
    if call.tool is None:
        return None  # a tool the conversation does not have shows nothing
    try:
        return call.tool.shown(call.arguments)
    except Exception:
        return None  # arguments that cannot be read send no event
