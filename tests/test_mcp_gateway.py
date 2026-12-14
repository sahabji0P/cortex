"""The MCP gateway's serving side: this backend as an MCP server.

The SDK's own client talks to the adapter over HTTP through a route, as an agent would,
with the app run in this process: no port is opened. The handler is a stand-in.
"""

import asyncio
import contextlib
import json
from collections.abc import AsyncGenerator, Mapping, Sequence
from typing import Any

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import ImageContent, ResourceLink, TextContent
from starlette.applications import Starlette
from starlette.routing import Route

from app.adapters import AdapterRegistry
from app.adapters.mcp_adp import McpResult
from app.adapters.mcp_gateway_adp import GatewayCaller, GatewayTool, McpGatewayAdapterClass

_PATH = "/v1/gateway/mcp"
# With a port: the gateway takes this machine's names with one, as a client sends them.
_URL = f"http://127.0.0.1:8000{_PATH}"
# The two ways the SDK's client can be told to open: with the handshake of the older
# versions, or by asking what the server speaks, which finds the newest version.
_MODES = pytest.mark.parametrize("mode", ["legacy", "auto"])
_SPOKEN = {"legacy": "2025-11-25", "auto": "2026-07-28"}
_AGENT = {
    "Authorization": "Bearer good",
    "Cortex-Directory": "/work/one",
    "User-Agent": "agent/1.0",
}

_FIND = GatewayTool(
    name="tracker__find",
    title="Find issues",
    description="Find the issues that mention a text.",
    input_schema={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
)
_PING = GatewayTool(name="ping", title=None, description="", input_schema={"type": "object"})


class _Handler:
    """Lets in one token, shows two tools, and answers a call with what it was given."""

    def __init__(self) -> None:
        self.result = McpResult(text="Done.", is_error=False)
        self.breaks = False
        self.admitted: list[GatewayCaller] = []
        self.listed: list[GatewayCaller] = []
        self.called: list[tuple[GatewayCaller, str, Mapping[str, object]]] = []

    async def admit(self, caller: GatewayCaller) -> bool:
        self.admitted.append(caller)
        return caller.token == "good"

    async def tools(self, caller: GatewayCaller) -> Sequence[GatewayTool]:
        self.listed.append(caller)
        if self.breaks:
            raise RuntimeError("the password is hunter2")
        return [_FIND, _PING]

    async def call(
        self, caller: GatewayCaller, name: str, arguments: Mapping[str, object]
    ) -> McpResult:
        self.called.append((caller, name, arguments))
        if self.breaks:
            raise RuntimeError("the password is hunter2")
        return self.result


def _app(gateway: McpGatewayAdapterClass) -> Starlette:
    return Starlette(routes=[Route(_PATH, endpoint=gateway.app, methods=["GET", "POST", "DELETE"])])


@contextlib.asynccontextmanager
async def _served(handler: _Handler) -> AsyncGenerator[Starlette]:
    gateway = McpGatewayAdapterClass()
    gateway.serve(handler)
    await gateway.initialize()
    try:
        yield _app(gateway)
    finally:
        await gateway.close()


def _http(app: Starlette, headers: Mapping[str, str] | None = None) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers)


@contextlib.asynccontextmanager
async def _agent(
    app: Starlette, mode: str, headers: Mapping[str, str] = _AGENT
) -> AsyncGenerator[Client]:
    async with (
        _http(app, headers) as http,
        Client(streamable_http_client(_URL, http_client=http), mode=mode) as client,
    ):
        yield client


def _request(method: str, params: Mapping[str, object] | None = None) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}


async def _post(
    app: Starlette, headers: Mapping[str, str], body: Mapping[str, object] | None = None
) -> httpx2.Response:
    """One message sent by hand, as the older versions of the protocol send one."""
    async with _http(app) as http:
        return await http.post(
            _URL,
            json=body or _request("tools/list"),
            headers={"Accept": "application/json, text/event-stream", **headers},
        )


def _answered(response: httpx2.Response) -> dict[str, Any]:
    """The reply in a response sent as a stream of events."""
    lines = [line for line in response.text.splitlines() if line.startswith("data: {")]
    return json.loads(lines[-1].removeprefix("data: "))


@_MODES
async def test_tools_are_listed_as_the_handler_gives_them(mode: str) -> None:
    async with _served(_Handler()) as app, _agent(app, mode) as client:
        listed = (await client.list_tools()).tools
        spoken, info = client.protocol_version, client.server_info

    assert [
        GatewayTool(tool.name, tool.title, tool.description or "", tool.input_schema)
        for tool in listed
    ] == [_FIND, _PING]
    assert spoken == _SPOKEN[mode]
    assert info is not None and (info.name, info.title) == ("cortex", "Cortex")


@_MODES
@pytest.mark.parametrize("is_error", [False, True])
async def test_a_call_s_result_comes_back_as_the_handler_returned_it(
    mode: str, is_error: bool
) -> None:
    handler = _Handler()
    blocks = (
        TextContent(type="text", text="Two are open."),
        ImageContent(type="image", data="aGk=", mime_type="image/png"),
        ResourceLink(type="resource_link", name="report", uri="file:///report.txt"),
    )
    handler.result = McpResult(
        text="not what is sent", is_error=is_error, content=blocks, structured={"open": 2}
    )

    async with _served(handler) as app, _agent(app, mode) as client:
        result = await client.call_tool("tracker__find", {"text": "crash"})

    assert tuple(result.content) == blocks
    assert result.structured_content == {"open": 2}
    assert result.is_error is is_error
    assert [(name, arguments) for _, name, arguments in handler.called] == [
        ("tracker__find", {"text": "crash"})
    ]


@_MODES
async def test_a_result_with_only_text_is_sent_as_one_text_block(mode: str) -> None:
    handler = _Handler()

    async with _served(handler) as app, _agent(app, mode) as client:
        said = await client.call_tool("ping")
        handler.result = McpResult(text="", is_error=False)
        silent = await client.call_tool("ping")

    assert said.content == [TextContent(type="text", text="Done.")]
    assert (said.structured_content, said.is_error) == (None, False)
    assert silent.content == []
    # A call that gave no arguments reaches the handler with none, not with null.
    assert handler.called[0][2] == {}


@pytest.mark.parametrize(("mode", "sent"), [("legacy", None), ("auto", [4, 9])])
async def test_structured_content_that_is_not_an_object_only_reaches_a_newer_client(
    mode: str, sent: object
) -> None:
    handler = _Handler()
    handler.result = McpResult(text="[4, 9]", is_error=False, structured=[4, 9])

    async with _served(handler) as app, _agent(app, mode) as client:
        result = await client.call_tool("ping")

    # An older client cannot be sent a list there: it still gets the result, as text.
    assert result.structured_content == sent
    assert result.content == [TextContent(type="text", text="[4, 9]")]
    assert not result.is_error


async def test_a_client_of_2025_06_18_is_served_with_no_session() -> None:
    handler = _Handler()
    headers = {**_AGENT, "MCP-Protocol-Version": "2025-06-18"}
    hello = _request(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "agent", "version": "1.0"},
        },
    )

    async with _served(handler) as app:
        opened = await _post(app, _AGENT, hello)
        listed = await _post(app, headers)
        called = await _post(app, headers, _request("tools/call", {"name": "ping"}))

    assert _answered(opened)["result"]["protocolVersion"] == "2025-06-18"
    assert "mcp-session-id" not in opened.headers
    assert [tool["name"] for tool in _answered(listed)["result"]["tools"]] == [
        "tracker__find",
        "ping",
    ]
    assert _answered(called)["result"]["content"] == [{"type": "text", "text": "Done."}]


@_MODES
async def test_the_handler_is_told_who_sent_each_request(mode: str) -> None:
    handler = _Handler()
    other = {
        "Authorization": "Bearer good",
        "Cortex-Directory": "/work/two",
        "User-Agent": "other/2.0",
    }
    first = GatewayCaller(token="good", directory="/work/one", client="agent/1.0")
    second = GatewayCaller(token="good", directory="/work/two", client="other/2.0")

    async with _served(handler) as app:
        async with _agent(app, mode) as client:
            await client.call_tool("tracker__find", {"text": "a"})
        async with _agent(app, mode, other) as client:
            await client.list_tools()
            await client.call_tool("ping")

    assert [caller for caller, _, _ in handler.called] == [first, second]
    # The SDK may list the tools on its own around a call, always for the same caller.
    assert set(handler.listed) <= {first, second} and second in handler.listed
    assert set(handler.admitted) == {first, second}


def test_a_caller_does_not_print_its_token() -> None:
    caller = GatewayCaller(token="cortex_secret", directory="/work", client="agent/1.0")

    assert "cortex_secret" not in repr(caller) and "/work" in repr(caller)


@pytest.mark.parametrize(
    ("headers", "caller"),
    [
        ({}, GatewayCaller(None, None, "python-httpx2")),
        ({"Authorization": "Basic abc"}, GatewayCaller(None, None, "python-httpx2")),
        ({"Authorization": "Bearer "}, GatewayCaller(None, None, "python-httpx2")),
        ({"Authorization": "bearer  t-1 "}, GatewayCaller("t-1", None, "python-httpx2")),
        ({"Cortex-Directory": "  "}, GatewayCaller(None, None, "python-httpx2")),
        ({"Cortex-Directory": " /work/a b "}, GatewayCaller(None, "/work/a b", "python-httpx2")),
        ({"User-Agent": ""}, GatewayCaller(None, None, None)),
    ],
)
async def test_what_a_request_s_headers_say_of_its_sender(
    headers: dict[str, str], caller: GatewayCaller
) -> None:
    handler = _Handler()

    async with _served(handler) as app:
        await _post(app, headers)

    [told] = handler.admitted
    assert (told.token, told.directory) == (caller.token, caller.directory)
    # The test's own client names itself, with its version, unless told not to.
    assert (told.client or "").split("/")[0] == (caller.client or "")


@pytest.mark.parametrize("encoding", ["utf-8", "latin-1"])
async def test_a_directory_with_letters_outside_ascii_arrives_as_it_was_sent(
    encoding: str,
) -> None:
    handler = _Handler()
    sent = {
        "Accept": "application/json, text/event-stream",
        "Authorization": "Bearer good",
        "Cortex-Directory": "/work/café".encode(encoding),
    }

    # Sent as bytes: a header sent as text would be encoded by the client's own choice.
    async with _served(handler) as app, _http(app) as http:
        await http.post(_URL, json=_request("tools/list"), headers=sent)

    # What is let in and what is listed are told the same directory.
    assert [caller.directory for caller in (*handler.admitted, *handler.listed)] == [
        "/work/café",
        "/work/café",
    ]


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer stolen"}])
async def test_a_request_with_no_token_that_is_let_in_gets_401(headers: dict[str, str]) -> None:
    handler = _Handler()

    async with _served(handler) as app:
        listing = await _post(app, headers)
        calling = await _post(app, headers, _request("tools/call", {"name": "ping"}))

    for response in (listing, calling):
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
        assert response.json()["code"] == "unauthorized"
        assert response.json()["message"]
    assert (handler.listed, handler.called) == ([], [])


async def test_a_web_page_and_another_host_s_name_are_turned_away() -> None:
    handler = _Handler()

    async with _served(handler) as app:
        page = await _post(app, {**_AGENT, "Origin": "http://127.0.0.1:8000"})
        admitted_a_page = list(handler.admitted)
        rebound = await _post(app, {**_AGENT, "Host": "evil.example.com:8000"})

    assert (page.status_code, page.json()["code"]) == (403, "forbidden")
    assert admitted_a_page == []
    assert rebound.status_code == 421
    assert (handler.listed, handler.called) == ([], [])


@_MODES
async def test_a_handler_that_raises_is_answered_without_the_exception_s_words(
    mode: str,
) -> None:
    handler = _Handler()
    handler.breaks = True

    async with _served(handler) as app, _agent(app, mode) as client:
        result = await client.call_tool("ping", {"text": "a"})
        with pytest.raises(MCPError) as listing:
            await client.list_tools()

    assert result.is_error
    [block] = result.content
    assert isinstance(block, TextContent) and "tool failed" in block.text
    assert "could not be listed" in listing.value.message
    assert "hunter2" not in f"{result} {listing.value.error}"


async def test_a_get_is_refused_as_there_is_no_stream_to_open() -> None:
    async with _served(_Handler()) as app, _http(app) as http:
        got = await http.get(_URL, headers={**_AGENT, "Accept": "text/event-stream"})
        unknown = await http.get(_URL, headers={"Accept": "text/event-stream"})

    assert (got.status_code, got.headers["allow"]) == (405, "POST")
    assert unknown.status_code == 401


async def test_until_it_has_a_handler_and_runs_every_request_gets_503() -> None:
    gateway = McpGatewayAdapterClass()
    app = _app(gateway)
    handler = _Handler()

    await gateway.initialize()
    unserved = await _post(app, _AGENT)
    await gateway.close()

    gateway.serve(handler)
    closed = await _post(app, _AGENT)

    assert (unserved.status_code, closed.status_code) == (503, 503)
    assert unserved.json()["code"] == "unavailable"
    assert handler.admitted == []


async def test_it_opens_and_closes_from_whichever_tasks_call_it() -> None:
    gateway = McpGatewayAdapterClass()
    gateway.serve(_Handler())
    app = _app(gateway)

    # As the adapter registry does it: `gather` runs each in a task of its own.
    await asyncio.gather(gateway.initialize())
    served = await _post(app, _AGENT)
    await asyncio.gather(gateway.close())
    # A second run is a new session manager: the SDK's cannot be run twice.
    await gateway.initialize()
    again = await _post(app, _AGENT)
    await gateway.close()

    assert (served.status_code, again.status_code) == (200, 200)


async def test_closing_before_it_has_opened_is_harmless() -> None:
    never = McpGatewayAdapterClass()
    await never.close()

    gateway = McpGatewayAdapterClass()
    gateway.serve(_Handler())
    opening = asyncio.create_task(gateway.initialize())
    await asyncio.sleep(0)
    assert not opening.done()
    async with asyncio.timeout(1):
        await gateway.close()
        await opening
    after = await _post(_app(gateway), _AGENT)

    assert after.status_code == 503


async def test_the_adapter_registry_opens_and_closes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    async def nothing(_self: object) -> None:
        pass

    registry = AdapterRegistry()
    # Every other service stays shut: only the gateway's own opening and closing run.
    with monkeypatch.context() as patched:
        for name in (
            "DocDBAdapterClass",
            "OpenAIAdapterClass",
            "AnthropicAdapterClass",
            "CartesiaSTTAdapterClass",
            "CartesiaTTSAdapterClass",
            "ParallelAdapterClass",
            "McpAdapterClass",
            "CLIProxyAdapterClass",
        ):
            patched.setattr(f"app.adapters.{name}.initialize", nothing)
            patched.setattr(f"app.adapters.{name}.close", nothing)

        await registry.initialize()
        registry.McpGateway.serve(_Handler())
        app = _app(registry.McpGateway)
        running = await _post(app, _AGENT)
        await registry.close()
        closed = await _post(app, _AGENT)

    assert (running.status_code, closed.status_code) == (200, 503)
