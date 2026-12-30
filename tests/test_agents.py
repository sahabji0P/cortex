"""Agents: the programs outside Cortex that are let in to the MCP gateway, and their tokens."""

import asyncio
import hashlib
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from bson import ObjectId
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.errors import ConflictError, NotFoundError
from app.entities.agent_ent import AgentEntityClass
from app.main import app
from app.routers.gateway.controller import router
from app.routers.gateway.service import GatewayServiceV1Class, get_gateway_service_v1
from tests.test_chat import _DocDB, _docdb


def _agents() -> tuple[AgentEntityClass, _DocDB]:
    docdb, adapter = _docdb()
    return AgentEntityClass(docdb=adapter), docdb


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _stored(docdb: _DocDB) -> dict[str, Any]:
    (document,) = docdb.collections["Agents"]
    return document


async def test_a_token_is_given_once_and_only_its_hash_is_kept() -> None:
    agents, docdb = _agents()

    made, token = await agents.create("  Agent One  ")

    assert token.startswith("cortex_")
    # 32 random bytes, as text an address or a header takes.
    assert len(token.removeprefix("cortex_")) == 43
    assert made.name == "Agent One"
    assert made.token_hash == _sha(token)
    assert (made.last_used_at, made.last_directory, made.last_client) == (None, None, None)
    assert _stored(docdb)["token_hash"] == _sha(token)
    assert token not in repr(docdb.collections)
    assert await agents.get(str(made.id)) == made


async def test_agents_are_listed_in_the_order_they_were_added() -> None:
    agents, docdb = _agents()
    await agents.create("Agent One")
    await agents.create("Agent Two")
    docdb.collections["Agents"].reverse()

    assert [agent.name for agent in await agents.list_all()] == ["Agent One", "Agent Two"]


async def test_an_agent_is_known_by_its_token_and_no_other() -> None:
    agents, _ = _agents()
    one, token = await agents.create("Agent One")
    two, other = await agents.create("Agent Two")

    assert token != other
    assert await agents.by_token(token) == one
    assert await agents.by_token(other) == two
    for wrong in ("", "cortex_", f"{token}x", token.upper(), _sha(token)):
        assert await agents.by_token(wrong) is None


async def test_a_new_token_replaces_the_old_one_at_once() -> None:
    agents, docdb = _agents()
    made, old = await agents.create("Agent One")

    updated, new = await agents.new_token(str(made.id))

    assert new != old and new.startswith("cortex_")
    assert await agents.by_token(old) is None
    assert await agents.by_token(new) == updated
    assert updated.id == made.id and updated.updated_at > made.updated_at
    assert new not in repr(docdb.collections)


@pytest.mark.parametrize("name", ["", "   ", "x" * 101])
async def test_a_name_that_is_blank_or_too_long_is_not_stored(name: str) -> None:
    agents, docdb = _agents()
    made, _ = await agents.create("Agent One")

    with pytest.raises(ValidationError):
        await agents.create(name)
    with pytest.raises(ValidationError):
        await agents.rename(str(made.id), name)

    assert _stored(docdb)["name"] == "Agent One"


async def test_no_two_agents_share_a_name_whatever_its_case() -> None:
    agents, _ = _agents()
    await agents.create("Agent One")
    two, _ = await agents.create("Agent Two")

    with pytest.raises(ConflictError, match="There is an agent called Agent One already"):
        await agents.create("  AGENT one ")
    with pytest.raises(ConflictError, match="There is an agent called Agent One already"):
        await agents.rename(str(two.id), "agent ONE")

    assert [agent.name for agent in await agents.list_all()] == ["Agent One", "Agent Two"]


async def test_two_agents_made_at_once_do_not_get_one_name() -> None:
    agents, _ = _agents()

    outcomes = await asyncio.gather(
        agents.create("Agent One"), agents.create("agent one"), return_exceptions=True
    )

    assert sum(isinstance(outcome, ConflictError) for outcome in outcomes) == 1
    assert len(await agents.list_all()) == 1


async def test_an_agent_is_renamed_and_keeps_its_token() -> None:
    agents, _ = _agents()
    made, token = await agents.create("Agent One")

    # Its own name in another case is not another agent's.
    assert (await agents.rename(str(made.id), "AGENT ONE")).name == "AGENT ONE"
    renamed = await agents.rename(str(made.id), " Agent Three ")

    assert renamed.name == "Agent Three"
    assert renamed.updated_at > made.updated_at
    assert await agents.by_token(token) == await agents.get(str(made.id))
    assert (await agents.get(str(made.id))).name == "Agent Three"


@pytest.mark.parametrize("agent_id", ["nope", "", str(ObjectId())])
async def test_an_agent_that_is_not_there_is_not_found(agent_id: str) -> None:
    agents, _ = _agents()

    with pytest.raises(NotFoundError, match="Agent not found"):
        await agents.get(agent_id)
    with pytest.raises(NotFoundError):
        await agents.rename(agent_id, "Agent One")
    with pytest.raises(NotFoundError):
        await agents.new_token(agent_id)
    with pytest.raises(NotFoundError):
        await agents.delete(agent_id)


async def test_only_the_ids_of_agents_there_are_are_kept_in_the_order_given() -> None:
    agents, _ = _agents()
    one, _ = await agents.create("Agent One")
    two, _ = await agents.create("Agent Two")
    gone, _ = await agents.create("Agent Three")
    await agents.delete(str(gone.id))

    given = [str(two.id), "nope", str(gone.id), "", str(ObjectId()), str(one.id)]

    assert await agents.existing(given) == [str(two.id), str(one.id)]
    assert await agents.existing([]) == []


async def test_the_first_request_of_an_agent_is_written_down() -> None:
    agents, _ = _agents()
    made, _ = await agents.create("Agent One")
    before = datetime.now(UTC)

    await agents.seen(made, "/work/project", "a-client/1.0 " + "x" * 300)
    read = await agents.get(str(made.id))

    assert read.last_used_at is not None and read.last_used_at >= before
    assert read.last_directory == "/work/project"
    assert read.last_client is not None and len(read.last_client) == 200
    # Being used is not being changed.
    assert read.updated_at == made.updated_at


async def test_a_request_that_says_nothing_new_is_written_down_once_a_minute() -> None:
    agents, docdb = _agents()
    made, _ = await agents.create("Agent One")
    long = "a-client/1.0 " + "x" * 300
    await agents.seen(made, "/work/project", long)

    async def again(since: timedelta) -> bool:
        """Whether the same request, this long after the one stored, writes a new time."""
        at = datetime.now(UTC) - since
        _stored(docdb)["last_used_at"] = at.replace(tzinfo=None)
        await agents.seen(await agents.get(str(made.id)), "/work/project", long)
        return (await agents.get(str(made.id))).last_used_at != at

    assert not await again(timedelta(seconds=30))
    assert await again(timedelta(seconds=61))


@pytest.mark.parametrize(
    ("directory", "client"),
    [
        pytest.param("/work/other", "a-client/1.0", id="another directory"),
        pytest.param("/work/project", "another-client/2.0", id="another client"),
        pytest.param(None, "a-client/1.0", id="no directory"),
        pytest.param("/work/project", None, id="no client"),
    ],
)
async def test_a_request_that_says_something_else_is_written_down_at_once(
    directory: str | None, client: str | None
) -> None:
    agents, _ = _agents()
    made, _ = await agents.create("Agent One")
    await agents.seen(made, "/work/project", "a-client/1.0")
    first = await agents.get(str(made.id))

    await agents.seen(first, directory, client)
    read = await agents.get(str(made.id))

    assert (read.last_directory, read.last_client) == (directory, client)
    assert read.last_used_at != first.last_used_at


async def test_a_directory_and_a_client_are_kept_no_longer_than_they_may_be() -> None:
    agents, _ = _agents()
    made, _ = await agents.create("Agent One")

    await agents.seen(made, "/" + "d" * 5_000, "c" * 5_000)
    read = await agents.get(str(made.id))

    assert (len(read.last_directory or ""), len(read.last_client or "")) == (1_000, 200)


async def test_a_request_from_an_agent_deleted_meanwhile_does_not_bring_it_back() -> None:
    agents, docdb = _agents()
    made, _ = await agents.create("Agent One")
    await agents.delete(str(made.id))

    await agents.seen(made, "/work/project", "a-client/1.0")

    assert docdb.collections["Agents"] == []


async def test_a_request_that_cannot_be_written_down_is_logged_and_not_raised(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents, docdb = _agents()
    made, _ = await agents.create("Agent One")

    async def away(*_: Any, **__: Any) -> int:
        raise ConnectionError("the database went away")

    monkeypatch.setattr(docdb, "update", away)
    with caplog.at_level(logging.ERROR):
        await agents.seen(made, "/work/project", "a-client/1.0")

    assert f"agent {made.id}: its latest request could not be written down" in caplog.text
    assert made.token_hash not in caplog.text


async def test_a_delete_tells_who_asked_and_one_that_raises_does_not_stop_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    agents, _ = _agents()
    one, token = await agents.create("Agent One")
    two, _ = await agents.create("Agent Two")
    told: list[tuple[str, str]] = []

    async def raises(agent_id: str) -> None:
        told.append(("first", agent_id))
        raise RuntimeError("it broke")

    async def listens(agent_id: str) -> None:
        # The agent is gone by the time it is told.
        assert await agents.by_token(token) is None
        told.append(("second", agent_id))

    agents.when_deleted(raises)
    agents.when_deleted(listens)
    with caplog.at_level(logging.ERROR):
        await agents.delete(str(one.id))

    assert told == [("first", str(one.id)), ("second", str(one.id))]
    assert f"agent {one.id} was deleted, but not all that follows was done" in caplog.text
    assert [agent.id for agent in await agents.list_all()] == [two.id]
    # One that is not there tells no one.
    with pytest.raises(NotFoundError):
        await agents.delete(str(one.id))
    assert len(told) == 2


# ---- the routes the app manages them with


@pytest.fixture
def routes() -> Iterator[tuple[TestClient, AgentEntityClass]]:
    """The app's routes, over agents of this test's own.

    The client is never entered, so the app's startup is not run: nothing here reaches a
    database or starts a watch.
    """
    agents, _ = _agents()
    service = GatewayServiceV1Class(agents)
    app.dependency_overrides[get_gateway_service_v1] = lambda: service
    yield TestClient(app), agents
    app.dependency_overrides.clear()


_SENT = {
    "id",
    "name",
    "last_used_at",
    "last_directory",
    "last_client",
    "created_at",
    "updated_at",
}


def test_the_routes_are_the_ones_a_client_expects() -> None:
    found = {
        (method, route.path, route.status_code)
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in route.methods
    }

    assert found == {
        ("GET", "/v1/gateway/agents", None),
        ("POST", "/v1/gateway/agents", 201),
        ("PATCH", "/v1/gateway/agents/{agent_id}", None),
        ("POST", "/v1/gateway/agents/{agent_id}/token", None),
        ("DELETE", "/v1/gateway/agents/{agent_id}", 204),
    }


def test_an_agent_is_added_renamed_given_a_new_token_and_removed(
    routes: tuple[TestClient, AgentEntityClass],
) -> None:
    client, _ = routes

    made = client.post("/v1/gateway/agents", json={"name": " Agent One "})
    assert made.status_code == 201
    token = made.json()["token"]
    agent_id = made.json()["id"]
    assert set(made.json()) == {*_SENT, "token"}
    assert made.json()["name"] == "Agent One"
    assert (made.json()["last_used_at"], made.json()["last_directory"]) == (None, None)
    assert made.json()["last_client"] is None
    assert client.post("/v1/gateway/agents", json={"name": "Agent Two"}).status_code == 201

    listed = client.get("/v1/gateway/agents")
    assert listed.status_code == 200
    assert [one["name"] for one in listed.json()] == ["Agent One", "Agent Two"]
    assert all(set(one) == _SENT for one in listed.json())
    assert token not in listed.text

    renamed = client.patch(f"/v1/gateway/agents/{agent_id}", json={"name": "Agent Three"})
    assert renamed.status_code == 200
    assert set(renamed.json()) == _SENT
    assert renamed.json()["name"] == "Agent Three"

    replaced = client.post(f"/v1/gateway/agents/{agent_id}/token")
    assert replaced.status_code == 200
    assert set(replaced.json()) == {*_SENT, "token"}
    new = replaced.json()["token"]
    assert new != token

    for answer in (made, listed, renamed, replaced):
        assert "token_hash" not in answer.text
        assert _sha(token) not in answer.text and _sha(new) not in answer.text

    removed = client.delete(f"/v1/gateway/agents/{agent_id}")
    assert removed.status_code == 204 and removed.content == b""
    assert [one["name"] for one in client.get("/v1/gateway/agents").json()] == ["Agent Two"]


def test_an_agent_that_is_not_there_is_a_404(routes: tuple[TestClient, AgentEntityClass]) -> None:
    client, _ = routes

    for agent_id in ("nope", str(ObjectId())):
        for answer in (
            client.patch(f"/v1/gateway/agents/{agent_id}", json={"name": "Agent One"}),
            client.post(f"/v1/gateway/agents/{agent_id}/token"),
            client.delete(f"/v1/gateway/agents/{agent_id}"),
        ):
            assert answer.status_code == 404
            assert answer.json() == {"code": "not_found", "message": "Agent not found"}


def test_a_name_another_agent_has_is_a_409(routes: tuple[TestClient, AgentEntityClass]) -> None:
    client, _ = routes
    client.post("/v1/gateway/agents", json={"name": "Agent One"})
    two = client.post("/v1/gateway/agents", json={"name": "Agent Two"}).json()

    for answer in (
        client.post("/v1/gateway/agents", json={"name": "AGENT ONE"}),
        client.patch(f"/v1/gateway/agents/{two['id']}", json={"name": "agent one"}),
    ):
        assert answer.status_code == 409
        assert answer.json() == {
            "code": "conflict",
            "message": "There is an agent called Agent One already",
        }


@pytest.mark.parametrize(
    "sent", [{}, {"name": None}, {"name": ""}, {"name": "   "}, {"name": "x" * 101}]
)
def test_a_name_that_cannot_be_one_is_a_422(
    routes: tuple[TestClient, AgentEntityClass], sent: dict[str, Any]
) -> None:
    client, _ = routes
    made = client.post("/v1/gateway/agents", json={"name": "Agent One"}).json()

    assert client.post("/v1/gateway/agents", json=sent).status_code == 422
    assert client.patch(f"/v1/gateway/agents/{made['id']}", json=sent).status_code == 422
    assert [one["name"] for one in client.get("/v1/gateway/agents").json()] == ["Agent One"]
