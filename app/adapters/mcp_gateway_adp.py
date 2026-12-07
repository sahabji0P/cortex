"""
MCP gateway adapter: this backend as an MCP server, over Streamable HTTP, for agents that
run outside it.

It knows nothing of agents or connections: a `GatewayHandler` says who is let in, which
tools they see and what a call comes back with.

Every request stands alone. The protocol's newest version has no sessions and its older
ones are served without one, so nothing lasts from one request to the next, and the
client is never asked for anything, nor told anything unasked.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from mcp.server import Server, ServerRequestContext
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp_types import (
    INTERNAL_ERROR,
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from app.adapters.mcp_adp import ContentBlock, McpResult

__all__ = ["GatewayCaller", "GatewayHandler", "GatewayTool", "McpGatewayAdapterClass"]

_SERVER_NAME = "cortex"
_SERVER_TITLE = "Cortex"
# Only this machine, by name, and no web page: the SDK refuses any other `Host`, so a
# name made to point here (DNS rebinding) does not get in.
_SECURITY = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=["127.0.0.1:*", "localhost:*"],
    allowed_origins=[],
)
# What a caller is told when the handler raised: never why, which is for the log.
_CALL_FAILED = "The tool failed. Cortex's log says why."
_LIST_FAILED = "The tools could not be listed. Cortex's log says why."

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class GatewayCaller:
    """What one request says of who sent it.

    `token` is from `Authorization: Bearer <token>`: None when there is none, or it is
    not a Bearer. `directory` is the `Cortex-Directory` header, stripped, and `client`
    the `User-Agent`: each None when absent or blank.
    """

    # Not in what a caller prints as, so it cannot reach a log that way.
    token: str | None = field(repr=False)
    directory: str | None
    client: str | None


@dataclass(frozen=True, slots=True)
class GatewayTool:
    """A tool as a caller is shown it. Its input schema's root says `"type": "object"`."""

    name: str
    title: str | None
    description: str
    input_schema: Mapping[str, object]


class GatewayHandler(Protocol):
    """What the gateway does for a request. Each is told who sent that very request."""

    async def admit(self, caller: GatewayCaller) -> bool:
        """Whether the request is let in at all."""
        ...

    async def tools(self, caller: GatewayCaller) -> Sequence[GatewayTool]:
        """The tools this caller may use. Also asked before some calls, by the SDK."""
        ...

    async def call(
        self, caller: GatewayCaller, name: str, arguments: Mapping[str, object]
    ) -> McpResult:
        """Run one call. The name and arguments are the caller's, and may be anything."""
        ...


class _Helpers:
    """Group private gateway adapter functions."""

    @staticmethod
    def caller(headers: Headers) -> GatewayCaller:
        scheme, _, token = headers.get("authorization", "").partition(" ")
        bearer = token.strip() if scheme.lower() == "bearer" else ""
        return GatewayCaller(
            token=bearer or None,
            directory=_Helpers.directory(headers),
            client=headers.get("user-agent") or None,
        )

    @staticmethod
    def directory(headers: Headers) -> str | None:
        """The `Cortex-Directory` header, read as UTF-8 where it is that.

        HTTP's headers are read as Latin-1, which garbles a path sent as UTF-8, so the
        header's own bytes are read. One that is not UTF-8 is read as Latin-1.
        """
        raw = next((value for name, value in headers.raw if name == b"cortex-directory"), b"")
        try:
            text = raw.decode()
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
        return text.strip() or None

    @staticmethod
    def refusal(
        status: int, code: str, message: str, headers: Mapping[str, str] | None = None
    ) -> JSONResponse:
        """A request turned away before the protocol, in the shape of the app's errors."""
        return JSONResponse({"code": code, "message": message}, status, headers)

    @staticmethod
    def result(result: McpResult, protocol_version: str) -> CallToolResult:
        content: list[ContentBlock] = list(result.content)
        if not content and result.text:
            content = [TextContent(type="text", text=result.text)]
        structured: Any = result.structured
        # Before 2026-07-28 structured content can only be an object, and the SDK fails
        # the whole call for anything else. The content blocks still say the result.
        if protocol_version not in MODERN_PROTOCOL_VERSIONS and not isinstance(structured, dict):
            structured = None
        return CallToolResult(
            content=content, structured_content=structured, is_error=result.is_error
        )


class _App:
    """The ASGI app. An object, not a method: Starlette's `Route` would take a method for
    an endpoint that is handed a request and returns a response."""

    def __init__(self, serve: Callable[[Scope, Receive, Send], Awaitable[None]]) -> None:
        self._serve = serve

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._serve(scope, receive, send)


class McpGatewayAdapterClass:
    def __init__(self) -> None:
        self.app = _App(self._answer)
        self._server = Server(
            _SERVER_NAME,
            title=_SERVER_TITLE,
            on_list_tools=self._list_tools,
            on_call_tool=self._call_tool,
        )
        self._handler: GatewayHandler | None = None
        # The SDK's session manager, only while it runs, and the task that holds it.
        self._manager: StreamableHTTPSessionManager | None = None
        self._holding: asyncio.Task[None] | None = None
        self._closing = asyncio.Event()

    def serve(self, handler: GatewayHandler) -> None:
        """Set who answers the requests. Until then each one is answered 503."""
        self._handler = handler

    async def initialize(self) -> None:
        """Run the SDK's session manager, from here until `close`.

        A task of its own holds it: the task that enters it must be the one that leaves
        it, and `initialize` and `close` may be run by different tasks.
        """
        opened, closing = asyncio.Event(), asyncio.Event()
        holding = asyncio.create_task(self._hold(opened, closing))
        self._holding, self._closing = holding, closing
        waiting = asyncio.create_task(opened.wait())
        try:
            await asyncio.wait({waiting, holding}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiting.cancel()
        if holding.done() and not holding.cancelled():
            # It has ended already: this raises why, if it could not be run.
            holding.result()

    async def close(self) -> None:
        holding, self._holding = self._holding, None
        if holding is None:
            return
        self._closing.set()
        await asyncio.gather(holding, return_exceptions=True)

    async def _hold(self, opened: asyncio.Event, closing: asyncio.Event) -> None:
        # A new one each time: a manager cannot be run twice.
        manager = StreamableHTTPSessionManager(
            app=self._server, stateless=True, security_settings=_SECURITY
        )
        async with manager.run():
            self._manager = manager
            opened.set()
            try:
                await closing.wait()
            finally:
                self._manager = None

    async def _answer(self, scope: Scope, receive: Receive, send: Send) -> None:
        handler, manager = self._handler, self._manager
        if handler is None or manager is None:
            refusal = _Helpers.refusal(503, "unavailable", "The gateway is not ready.")
            await refusal(scope, receive, send)
            return
        headers = Headers(scope=scope)
        # Only a browser sends an `Origin`, and no web page is to use the gateway.
        if "origin" in headers:
            refusal = _Helpers.refusal(403, "forbidden", "The gateway is not for web pages.")
            await refusal(scope, receive, send)
            return
        if not await handler.admit(_Helpers.caller(headers)):
            refusal = _Helpers.refusal(
                401,
                "unauthorized",
                "The gateway needs a token it knows, sent as `Authorization: Bearer <token>`.",
                {"WWW-Authenticate": "Bearer"},
            )
            await refusal(scope, receive, send)
            return
        # A GET asks for a stream of what the server says unasked. This one never says
        # anything, and the SDK would hold the stream open for as long as the client did.
        if scope["method"] == "GET":
            refusal = _Helpers.refusal(
                405, "method_not_allowed", "The gateway has no stream to open.", {"Allow": "POST"}
            )
            await refusal(scope, receive, send)
            return
        await manager.handle_request(scope, receive, send)

    def _asking(self, ctx: ServerRequestContext[Any]) -> tuple[GatewayHandler, GatewayCaller]:
        """The handler, and who sent the HTTP request this very message came in."""
        request = ctx.request
        if self._handler is None or not isinstance(request, Request):
            raise RuntimeError("an MCP message came with no handler or no HTTP request")
        return self._handler, _Helpers.caller(request.headers)

    async def _list_tools(
        self, ctx: ServerRequestContext[Any], _params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        try:
            handler, caller = self._asking(ctx)
            tools = await handler.tools(caller)
            return ListToolsResult(
                tools=[
                    Tool(
                        name=tool.name,
                        title=tool.title,
                        description=tool.description,
                        input_schema=dict(tool.input_schema),
                    )
                    for tool in tools
                ]
            )
        except Exception:
            _log.exception("the gateway could not list the tools")
            # Said by us: left to the SDK, an older client is sent the exception's text.
            raise MCPError(code=INTERNAL_ERROR, message=_LIST_FAILED) from None

    async def _call_tool(
        self, ctx: ServerRequestContext[Any], params: CallToolRequestParams
    ) -> CallToolResult:
        try:
            handler, caller = self._asking(ctx)
            result = await handler.call(caller, params.name, params.arguments or {})
            return _Helpers.result(result, ctx.protocol_version)
        except Exception:
            _log.exception("a gateway call of %r failed", params.name)
            return CallToolResult(
                content=[TextContent(type="text", text=_CALL_FAILED)], is_error=True
            )
