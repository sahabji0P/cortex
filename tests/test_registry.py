"""The app's entities, made and wired together as the app makes them at startup."""

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest

from app.adapters.mcp_gateway_adp import McpGatewayAdapterClass
from app.entities import EntitiesRegistry
from app.entities.connection_ent import Connection, ConnectionTool
from app.main import app
from tests.test_chat import _DocDB
from tests.test_mcp_gateway import _answered, _request


class _Indexed(_DocDB):
    """The database, which takes the indexes the app asks for."""

    def __init__(self) -> None:
        super().__init__()
        self.indexes: list[str | None] = []

    async def create_index(self, collection: Any, keys: Any, **options: Any) -> str:
        self.indexes.append(options.get("name"))
        return str(options.get("name"))


class _Adapter:
    """Every outside service as a stand-in: nothing here reaches one."""

    def __init__(self) -> None:
        self.DocDB = _Indexed()
        self.OpenAI = SimpleNamespace(configured=False, is_set_up=lambda via: False)
        for name in ("Cache", "Mcp", "CLIProxy", "Anthropic", "SubQ", "Vercel", "Parallel"):
            setattr(self, name, SimpleNamespace(configured=False))
        self.CartesiaSTT = self.CartesiaTTS = SimpleNamespace()
        # The real one: it opens nothing until it is initialized, and no port ever.
        self.McpGateway = McpGatewayAdapterClass()


@pytest.fixture(autouse=True)
def registry_as_it_was() -> Iterator[None]:
    """The registry is the app's, shared by every test: what this one made is taken out,
    so no later test reaches these stand-ins through it."""
    before = set(vars(EntitiesRegistry))
    yield
    for name in set(vars(EntitiesRegistry)) - before:
        delattr(EntitiesRegistry, name)


async def test_a_gems_workers_are_wired_to_chat_calls_and_the_sink_and_resumed() -> None:
    adapter = _Adapter()

    await EntitiesRegistry.initialize(cast("Any", adapter))
    await EntitiesRegistry.resume()

    workers = EntitiesRegistry.Workers
    # Chat runs their tasks, and both chat and calls offer a gem its tools for them.
    assert workers._run == EntitiesRegistry.Chat.work  # pyright: ignore[reportPrivateUsage]
    assert EntitiesRegistry.Chat._workers is workers  # pyright: ignore[reportPrivateUsage]
    assert EntitiesRegistry.Call._workers is workers  # pyright: ignore[reportPrivateUsage]
    # Their answers come in through the sink every watch hands its events to.
    assert workers._sink is EntitiesRegistry.Events  # pyright: ignore[reportPrivateUsage]
    assert "gems_workers" in adapter.DocDB.indexes


async def test_the_gateways_agents_are_kept_and_found_by_their_token() -> None:
    adapter = _Adapter()

    await EntitiesRegistry.initialize(cast("Any", adapter))
    made, token = await EntitiesRegistry.Agents.create("Agent One")

    assert await EntitiesRegistry.Agents.by_token(token) == made
    assert "agents_token_hash" in adapter.DocDB.indexes


def _connection(agent: str) -> Connection:
    now = datetime.now(UTC)
    return Connection(
        key="tracker",
        name="Tracker",
        url="https://tools.example.com/mcp",
        agents=[agent],
        tools=[ConnectionTool(name="ping", input_schema='{"type": "object"}')],
        checked_at=now,
        created_at=now,
        updated_at=now,
    )


async def test_the_gateway_answers_through_the_app_at_its_own_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _Adapter()
    path = "/v1/gateway/mcp"
    accepts = {"Accept": "application/json, text/event-stream"}
    listing = _request("tools/list")
    # No port: the requests are handed to the app in this process. It is not started, so
    # what its start would leave on it is put there by hand.
    monkeypatch.delattr(app.state, "adapter", raising=False)

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
    ) as http:
        starting = await http.post(path, json=listing, headers=accepts)
        await EntitiesRegistry.initialize(cast("Any", adapter))
        agent, token = await EntitiesRegistry.Agents.create("Agent One")
        await adapter.DocDB.insert(_connection(str(agent.id)))
        await adapter.McpGateway.initialize()
        monkeypatch.setattr(app.state, "adapter", adapter, raising=False)
        known = {**accepts, "Authorization": f"Bearer {token}"}
        try:
            unknown = await http.post(path, json=listing, headers=accepts)
            listed = await http.post(path, json=listing, headers=known)
            streamed = await http.get(path, headers=known)
        finally:
            await adapter.McpGateway.close()

    # Answered at the path itself: no redirect to one with a slash after it.
    assert [answer.status_code for answer in (starting, unknown, listed, streamed)] == [
        503,
        401,
        200,
        405,
    ]
    assert starting.json()["code"] == "unavailable"
    assert [tool["name"] for tool in _answered(listed)["result"]["tools"]] == ["tracker__ping"]


async def test_a_deleted_agent_is_taken_out_of_the_connections() -> None:
    adapter = _Adapter()
    await EntitiesRegistry.initialize(cast("Any", adapter))
    agent, _ = await EntitiesRegistry.Agents.create("Agent One")
    await adapter.DocDB.insert(_connection(str(agent.id)))

    await EntitiesRegistry.Agents.delete(str(agent.id))

    (after,) = await EntitiesRegistry.Connections.list_all()
    assert after.agents == []
