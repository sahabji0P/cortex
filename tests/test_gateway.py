"""The gateway, all of it together: an agent outside Cortex using the user's connections.

The SDK's own client talks to the gateway over HTTP, the gateway asks the real entities,
and they reach tool servers run in this process. No port is opened and nothing outside
this process is reached: the database and the tool servers are the other tests' fakes.
"""

import contextlib
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent
from starlette.applications import Starlette

from app.adapters.mcp_adp import McpAdapterClass
from app.adapters.mcp_gateway_adp import GatewayCaller, McpGatewayAdapterClass
from app.entities.agent_ent import Agent, AgentEntityClass
from app.entities.connection_ent import Connection, ConnectionEntityClass
from app.entities.gateway_ent import GatewayEntityClass
from app.entities.gem_ent import GemEntityClass
from tests.test_chat import _docdb
from tests.test_connection_sign_in import _CLOSE, _OPEN, _SignInWorld, _told, _world
from tests.test_connections import _URL, _Servers
from tests.test_mcp_gateway import _MODES, _agent, _app, _post

_CHARTS = "https://charts.example.com/mcp"
_BLOCKS = [
    TextContent(type="text", text="x" * 30_000),
    ImageContent(type="image", data="aGk=", mime_type="image/png"),
]
_TRACKER = ["tracker__find_issues", "tracker__close_issue", "tracker__files_read_601e4e"]


def _charts() -> MCPServer:
    """A tool server whose result is more than text, and longer than a gem is given."""
    server = MCPServer("charts")

    @server.tool()
    async def draw(kind: str) -> CallToolResult:
        return CallToolResult(
            content=list(_BLOCKS), structured_content={"open": 2}, is_error=kind == "wrong"
        )

    return server


def _headers(token: str, directory: str | None = None) -> dict[str, str]:
    said = {"Authorization": f"Bearer {token}", "User-Agent": "agent/1.0"}
    return said if directory is None else {**said, "Cortex-Directory": directory}


@contextlib.asynccontextmanager
async def _gateway(
    agents: AgentEntityClass, connections: ConnectionEntityClass
) -> AsyncGenerator[tuple[Starlette, GatewayEntityClass]]:
    """The gateway as the app wires it, behind a route of its own."""
    server = McpGatewayAdapterClass()
    entity = GatewayEntityClass(agents=agents, connections=connections, server=server)
    agents.when_deleted(connections.forget_agent)
    await server.initialize()
    try:
        yield _app(server), entity
    finally:
        await server.close()


class _Setup(SimpleNamespace):
    app: Starlette
    entity: GatewayEntityClass
    servers: _Servers
    mcp: McpAdapterClass
    agents: AgentEntityClass
    connections: ConnectionEntityClass
    one: Agent
    token: str

    @property
    def id(self) -> str:
        return str(self.one.id)

    async def connect(self, name: str = "Tracker", url: str = _URL, **fields: object) -> Connection:
        """A connection open to the one agent, unless the fields say otherwise."""
        made = await self.connections.create(name=name, url=url)
        return await self.connections.update(str(made.id), {"agents": [self.id], **fields})


@pytest.fixture
async def setup() -> AsyncGenerator[_Setup]:
    _, adapter = _docdb()
    servers = _Servers(**{_CHARTS: _charts()})
    mcp = McpAdapterClass(servers.open)
    agents = AgentEntityClass(docdb=adapter)
    connections = ConnectionEntityClass(
        docdb=adapter, mcp=mcp, gems=GemEntityClass(adapter), agents=agents
    )
    one, token = await agents.create("Agent One")
    async with _gateway(agents, connections) as (app, entity):
        yield _Setup(
            app=app,
            entity=entity,
            servers=servers,
            mcp=mcp,
            agents=agents,
            connections=connections,
            one=one,
            token=token,
        )
    await mcp.close()


async def _listed(client: Client) -> list[str]:
    return [tool.name for tool in (await client.list_tools(cache_mode="refresh")).tools]


def _text(result: CallToolResult) -> str:
    (block,) = result.content
    assert isinstance(block, TextContent)
    return block.text


@_MODES
async def test_an_agent_lists_only_the_tools_of_the_connections_open_to_it(
    setup: _Setup, mode: str
) -> None:
    other, other_token = await setup.agents.create("Agent Two")
    await setup.connect()
    await setup.connect("Charts", _CHARTS, agents=[str(other.id)])
    await setup.connect("Nobody", agents=[])

    async with _agent(setup.app, mode, _headers(setup.token)) as client:
        mine = await _listed(client)
    async with _agent(setup.app, mode, _headers(other_token)) as client:
        theirs = await _listed(client)

    assert (mine, theirs) == (_TRACKER, ["charts__draw"])


@_MODES
async def test_an_agent_sees_different_tools_inside_and_outside_a_directory(
    setup: _Setup, mode: str
) -> None:
    await setup.connect(directories=["/work"])
    await setup.connect("Charts", _CHARTS)
    seen: dict[str | None, list[str]] = {}

    for directory in ("/work/app", "/workshop", "work", "${workspaceFolder}", None):
        async with _agent(setup.app, mode, _headers(setup.token, directory)) as client:
            seen[directory] = await _listed(client)

    assert seen.pop("/work/app") == [*_TRACKER, "charts__draw"]
    assert list(seen.values()) == [["charts__draw"]] * 4


@_MODES
@pytest.mark.parametrize("kind", ["fine", "wrong"])
async def test_a_call_reaches_the_server_and_its_result_comes_back_whole(
    setup: _Setup, mode: str, kind: str
) -> None:
    await setup.connect("Charts", _CHARTS)

    async with _agent(setup.app, mode, _headers(setup.token)) as client:
        result = await client.call_tool("charts__draw", {"kind": kind})

    # Every block as the server sent it, the long one not cut.
    assert result.content == _BLOCKS
    assert result.structured_content == {"open": 2}
    assert result.is_error is (kind == "wrong")
    assert [server.url for server in setup.servers.opened][-1] == _CHARTS


@_MODES
async def test_a_connection_closed_after_its_tools_were_listed_is_refused_at_the_call(
    setup: _Setup, mode: str
) -> None:
    made = await setup.connect()

    async with _agent(setup.app, mode, _headers(setup.token)) as client:
        assert "tracker__close_issue" in await _listed(client)
        allowed = await client.call_tool("tracker__close_issue", {"number": 4})
        await setup.connections.update(str(made.id), {"agents": []})
        refused = await client.call_tool("tracker__close_issue", {"number": 4})

    assert (_text(allowed), allowed.is_error) == ("Closed #4.", False)
    assert (_text(refused), refused.is_error) == ("This tool is not available to you now.", True)


async def test_a_wrong_token_and_a_deleted_agent_s_token_get_401(setup: _Setup) -> None:
    await setup.connect()
    before = await _post(setup.app, _headers(setup.token))
    wrong = await _post(setup.app, _headers("cortex_not_a_token"))

    await setup.agents.delete(setup.id)
    after = await _post(setup.app, _headers(setup.token))

    assert before.status_code == 200
    assert (wrong.status_code, after.status_code) == (401, 401)


async def test_a_new_token_works_and_the_old_one_does_not(setup: _Setup) -> None:
    await setup.connect()
    _, new = await setup.agents.new_token(setup.id)

    old = await _post(setup.app, _headers(setup.token))
    async with _agent(setup.app, "auto", _headers(new)) as client:
        listed = await _listed(client)

    assert old.status_code == 401
    assert listed == _TRACKER


async def test_a_token_that_stops_working_between_two_requests_gets_nothing(
    setup: _Setup,
) -> None:
    # A request is let in before its tools are listed or its call is run.
    await setup.connect()
    caller = GatewayCaller(token=setup.token, directory=None, client=None)
    assert await setup.entity.admit(caller)
    assert not await setup.entity.admit(GatewayCaller(None, None, None))

    await setup.agents.new_token(setup.id)
    result = await setup.entity.call(caller, "tracker__close_issue", {"number": 4})

    assert await setup.entity.tools(caller) == []
    assert (result.text, result.is_error) == ("This tool is not available to you now.", True)


@_MODES
async def test_a_server_that_cannot_be_reached_is_an_error_result(setup: _Setup, mode: str) -> None:
    made = await setup.connect()
    del setup.servers.at[_URL]
    await setup.mcp.forget(made.server)

    async with _agent(setup.app, mode, _headers(setup.token)) as client:
        result = await client.call_tool("tracker__close_issue", {"number": 4})
        # The gateway carries on.
        listed = await _listed(client)

    assert (_text(result), result.is_error) == (
        "The tool could not be run: Tracker's server could not be reached, or did not "
        "answer as it should. Cortex's log says why.",
        True,
    )
    assert listed == _TRACKER


@_MODES
async def test_a_connection_that_needs_a_sign_in_answers_with_the_link(mode: str) -> None:
    async for world in _world(_SignInWorld()):
        agent, token = await world.agents.create("Agent One")
        made = await world.connections.create(name="Tracker", url=_OPEN, agents=[str(agent.id)])
        async with (
            _gateway(world.agents, world.connections) as (app, _),
            _agent(app, mode, _headers(token)) as client,
        ):
            result = await client.call_tool(_CLOSE, {"number": 4})

        link = f"http://127.0.0.1:8000/v1/connections/{made.id}/sign-in/start"
        assert result.is_error
        assert _text(result) == (
            "This tool needs the user to sign in to Tracker. They can sign in from "
            f"Connections in Cortex, or by opening this link: {link}"
        )
        after = await world.get(made)
        assert after.signs_in and not after.signed_in()
        assert after.refused_gems == []
        assert await _told(world) == [str(made.id)]


async def test_when_an_agent_came_and_what_it_said_is_written_down(setup: _Setup) -> None:
    await setup.connect()
    started = datetime.now(UTC)

    async with _agent(setup.app, "auto", _headers(setup.token, "/work/app/../one/")) as client:
        await client.list_tools()
    listed = await setup.agents.get(setup.id)
    async with _agent(setup.app, "auto", _headers(setup.token, "not/absolute")) as client:
        await client.call_tool("tracker__close_issue", {"number": 4})
    called = await setup.agents.get(setup.id)

    assert (listed.last_directory, listed.last_client) == ("/work/one", "agent/1.0")
    assert listed.last_used_at is not None and listed.last_used_at >= started
    assert (called.last_directory, called.last_client) == (None, "agent/1.0")


async def test_a_deleted_agent_is_gone_from_every_connection(setup: _Setup) -> None:
    other, _ = await setup.agents.create("Agent Two")
    both = await setup.connect(agents=[setup.id, str(other.id)])
    alone = await setup.connect("Charts", _CHARTS)

    await setup.agents.delete(setup.id)

    assert (await setup.connections.get(str(both.id))).agents == [str(other.id)]
    assert (await setup.connections.get(str(alone.id))).agents == []
