"""The app's entities, made and wired together as the app makes them at startup."""

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.entities import EntitiesRegistry
from tests.test_chat import _DocDB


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
        for name in ("Cache", "Mcp", "CLIProxy", "Anthropic", "Parallel"):
            setattr(self, name, SimpleNamespace(configured=False))
        self.CartesiaSTT = self.CartesiaTTS = SimpleNamespace()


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
