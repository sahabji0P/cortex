"""Stress probes of the `error` frame's `answers` and `gem`, the link version, and the
`context.changed` that a refused message must not send. Only what the task states."""

import asyncio
import json
from typing import Any, cast

import pytest

from tests.test_chat import _chat, _close, _open, _said
from tests.test_link_call import _setup as _call_setup
from tests.test_link_call import _open as _open_call
from tests.test_link_call import _close as _close_call
from tests.test_link_call import _eventually
from tests.test_probe_pr_compactions import _told_after

_EXTRA = {"type", "text"}


def _named(error: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in error.items() if k not in _EXTRA}


async def _error_for(frame: str | None, *, data: bool = False) -> dict[str, Any]:
    """Send `frame`, take the `error`, and check the socket still answers a message."""
    setup = await _chat(_said("Hi."))
    socket, linked = await _open(setup.service())
    socket.raw(frame)
    await socket.until("error")
    error = next(f for f in socket.frames if f["type"] == "error")
    socket.send(setup.gem.id, "hello")
    await socket.until("chat.done")
    assert not linked.done()
    await _close(socket, linked)
    return error


async def test_link_ready_is_version_10() -> None:
    setup = await _chat()
    socket, linked = await _open(setup.service())
    assert socket.frames[0] == {"type": "link.ready", "version": 10}
    await _close(socket, linked)


@pytest.mark.parametrize(
    ("frame", "named"),
    [
        # Spelled exactly: case and surrounding spaces are kept, not normalised.
        pytest.param({"type": "chat.send", "gem": "  AbC  ", "text": " "}, {"answers": "chat.send", "gem": "  AbC  "}, id="chat-send-spaced-gem"),
        pytest.param({"type": "chat.send", "gem": "é中", "text": ""}, {"answers": "chat.send", "gem": "é中"}, id="unicode-gem"),
        # An empty string is a string: it is sent, not left out.
        pytest.param({"type": "", "gem": ""}, {"answers": "", "gem": ""}, id="empty-strings"),
        # Neither is a string: both left out, not sent as null.
        pytest.param({"type": None, "gem": None}, {}, id="nulls"),
        pytest.param({"type": ["chat.send"], "gem": {"id": 1}}, {}, id="list-and-dict"),
        pytest.param({"type": 1.5, "gem": True}, {}, id="float-and-bool"),
        # Only one of them can be read.
        pytest.param({"type": "chat.send", "gem": ["x"], "text": " "}, {"answers": "chat.send"}, id="gem-list"),
        pytest.param({"type": False, "gem": "g"}, {"gem": "g"}, id="type-false"),
        # Another type that names a gem, unknown or unreadable.
        pytest.param({"type": "log.watch", "gem": 5}, {"answers": "log.watch"}, id="log-watch-int-gem"),
        pytest.param({"type": "call.playback", "delay": "soon"}, {"answers": "call.playback"}, id="playback-bad-delay"),
        pytest.param({"type": "nothing.here", "gem": "G1", "extra": 1}, {"answers": "nothing.here", "gem": "G1"}, id="unknown-type"),
    ],
)
async def test_error_names_only_what_is_a_string_and_leaves_the_rest_out(
    frame: dict[str, Any], named: dict[str, Any]
) -> None:
    error = await _error_for(json.dumps(frame))
    assert error["type"] == "error"
    assert error["text"]
    assert _named(error) == named  # a null would show here as a key
    assert not any(v is None for v in error.values())


@pytest.mark.parametrize(
    "frame",
    [
        pytest.param('{"type": "chat.send", "gem": "x"', id="cut-off"),
        pytest.param("", id="empty"),
        pytest.param("null", id="null"),
        pytest.param("7", id="number"),
        pytest.param('"chat.send"', id="string"),
        pytest.param("\x00\x01", id="control"),
        pytest.param("[" * 200_000, id="deep-array"),
        pytest.param('{"a":' * 100_000, id="deep-object"),
        pytest.param('{"type": "chat.send", "gem": "x", "text": ' + "[" * 100_000, id="deep-text"),
        pytest.param(
            '{"type": "chat.send", "gem": "x", "text": ' + "[" * 100_000 + "]" * 100_000 + "}",
            id="deep-text-closed",
        ),
    ],
)
async def test_a_frame_that_is_not_an_object_or_not_readable_gets_error_without_the_fields(
    frame: str,
) -> None:
    error = await _error_for(frame)
    assert error["type"] == "error"
    assert error["text"]
    if not frame.startswith('{"type"'):
        assert _named(error) == {}
    else:
        # Too deep for Python's reader, or not JSON: no fields can be read.
        assert _named(error) == {}


async def test_a_frame_with_no_text_and_no_bytes_gets_error_without_the_fields() -> None:
    setup = await _chat(_said("Hi."))
    socket, linked = await _open(setup.service())
    socket.raw(None)
    await socket.until("error")
    error = socket.frames[-1]
    assert error["text"]
    assert _named(error) == {}
    socket.send(setup.gem.id, "hello")
    await socket.until("chat.done")
    await _close(socket, linked)


async def test_a_too_long_or_blank_message_error_names_the_frame_and_gem() -> None:
    setup = await _chat(_said("Hi."))
    socket, linked = await _open(setup.service())
    gem = str(setup.gem.id).upper()
    for text in ("", "\t\n", "a" * 20_001):
        socket.raw(json.dumps({"type": "chat.send", "gem": gem, "text": text}))
    await socket.until("error", 3)
    errors = [f for f in socket.frames if f["type"] == "error"]
    assert [_named(e) for e in errors] == [{"answers": "chat.send", "gem": gem}] * 3
    await _close(socket, linked)


async def test_call_start_while_a_call_is_open_names_its_frame_and_gem_as_spelled() -> None:
    setup = await _call_setup()
    socket, linked = await _open_call(setup)
    setup.start(socket)
    await socket.until("call.ready")

    gem = str(setup.gem.id)
    socket.send(type="call.start", gem=f" {gem} ", first="assistant")
    socket.send(type="call.start", gem=12)
    await socket.until("error", 2)

    first, second = [f for f in socket.frames if isinstance(f, dict) and f["type"] == "error"]
    assert first == {
        "type": "error",
        "text": "a call is already open",
        "answers": "call.start",
        "gem": f" {gem} ",
    }
    assert second == {"type": "error", "text": "a call is already open", "answers": "call.start"}
    [conversation] = setup.voice.made
    assert conversation.closed == 0
    await _close_call(socket, linked)


async def test_a_refused_message_sends_no_context_changed_and_the_next_reply_sends_one() -> None:
    setup = await _chat(_said("One."))
    gem_id = str(setup.gem.id)

    async def go(socket: Any) -> None:
        socket.send("a" * 24, "nobody home")
        await socket.until("chat.error")
        socket.send(gem_id, "   ")
        await socket.until("error")
        socket.send(gem_id, "hello")
        await socket.until("chat.done")

    started: list[asyncio.Task[None]] = []
    told, frames = await _told_after(
        setup, lambda socket: started.append(asyncio.create_task(go(socket))), last="chat.done"
    )
    await asyncio.gather(*started)

    assert told == [gem_id]
    assert [f for f in frames if f["type"] == "context.changed"] == [
        {"type": "context.changed", "gem": gem_id}
    ]
    assert cast("int", [f["type"] for f in frames].index("context.changed")) > [
        f["type"] for f in frames
    ].index("chat.error")
