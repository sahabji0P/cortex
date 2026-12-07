"""
Agents: the programs outside Cortex that the user lets in to the MCP gateway.

An agent is a coding agent such as one run in a terminal or an editor, never a gem. It is
a name and a secret token, kept in the `Agents` collection. The token is shown once, when
it is made, and only its SHA-256 is kept: a request is known by the hash of the token it
carries, so no token is ever compared as text, stored or logged.
"""

import asyncio
import hashlib
import logging
import secrets
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated, ClassVar

from bson import ObjectId
from bson.errors import InvalidId
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from pydantic_mongo import PydanticObjectId

from app.adapters.docdb_adp import DocDBAdapterClass
from app.core.errors import ConflictError, NotFoundError
from app.core.times import UtcDatetime
from app.entities.gem_ent import name_key

__all__ = ["Agent", "AgentEntityClass", "AgentName"]

_NAME_MAX_LENGTH = 100
# How much of what a program calls itself is kept.
_CLIENT_MAX_LENGTH = 200
# And of the directory it says it is working in.
_DIRECTORY_MAX_LENGTH = 1_000
# Every token starts with this, so one found in a file can be told for what it is.
_TOKEN_PREFIX = "cortex_"
_TOKEN_BYTES = 32
# A request that says nothing new is written down only when the last one that was is
# older than this, so a busy agent costs one write now and then.
_SEEN_EVERY = timedelta(seconds=60)

_log = logging.getLogger(__name__)


def _check_name(value: str) -> str:
    if not (name := value.strip()):
        raise ValueError("An agent's name cannot be blank")
    if len(name) > _NAME_MAX_LENGTH:
        raise ValueError(f"An agent's name is at most {_NAME_MAX_LENGTH} characters")
    return name


# The rule for the name, shared by the entity and the routes' input.
type AgentName = Annotated[str, AfterValidator(_check_name)]


class Agent(BaseModel):
    """One program the user lets in, and when it last came."""

    __collection_name__: ClassVar[str] = "Agents"

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)

    id: PydanticObjectId = Field(default_factory=ObjectId, alias="_id")
    name: AgentName
    # The SHA-256 of its token, as hex. The token itself is not kept.
    token_hash: str
    # When its latest request to the gateway came, the directory that request named, and
    # what the program called itself in it. Each None until it is said.
    last_used_at: UtcDatetime | None = None
    last_directory: str | None = None
    last_client: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


def _agent_id(value: str) -> PydanticObjectId:
    try:
        return ObjectId(value)
    except (InvalidId, TypeError) as err:
        raise NotFoundError("Agent") from err


def _hashed(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _new_token() -> str:
    return f"{_TOKEN_PREFIX}{secrets.token_urlsafe(_TOKEN_BYTES)}"


class AgentEntityClass:
    """Add, read, rename and remove agents, and know one by its token."""

    def __init__(self, *, docdb: DocDBAdapterClass) -> None:
        self._docdb = docdb
        # Held from the check that no other agent has a name until it is saved with it.
        self._naming = asyncio.Lock()
        # Told the id of each agent that is deleted.
        self._deleted: list[Callable[[str], Awaitable[None]]] = []

    def when_deleted(self, callback: Callable[[str], Awaitable[None]]) -> None:
        """Tell `callback` the id of each agent that is deleted, once it is gone.

        The delete is over only once each is done. One that raises is logged, and the
        agent stays deleted.
        """
        self._deleted.append(callback)

    async def create(self, name: str) -> tuple[Agent, str]:
        """Add an agent, and give its token. This is the only time the token is seen.

        Raises `ConflictError` if another agent has that name.
        """
        token = _new_token()
        now = datetime.now(UTC)
        agent = Agent(name=name, token_hash=_hashed(token), created_at=now, updated_at=now)
        async with self._naming:
            await self._check_name_free(agent)
            await self._docdb.insert(agent)
        return agent, token

    async def list_all(self) -> list[Agent]:
        """Every agent, in the order they were added."""
        return await self._docdb.get_many(Agent, filters={}, sort=[("created_at", 1)])

    async def get(self, agent_id: str) -> Agent:
        found = await self._docdb.get(Agent, filters={"id": _agent_id(agent_id)})
        if found is None:
            raise NotFoundError("Agent")
        return found

    async def rename(self, agent_id: str, name: str) -> Agent:
        """Give the agent another name. Raises `ConflictError` if another agent has it."""
        async with self._naming:
            current = await self.get(agent_id)
            renamed = Agent.model_validate(
                {
                    **current.model_dump(by_alias=True),
                    "name": name,
                    "updated_at": datetime.now(UTC),
                }
            )
            await self._check_name_free(renamed)
            await self._write(renamed, {"name", "updated_at"})
        return renamed

    async def new_token(self, agent_id: str) -> tuple[Agent, str]:
        """Give the agent another token. The one it had stops working at once."""
        current = await self.get(agent_id)
        token = _new_token()
        updated = current.model_copy(
            update={"token_hash": _hashed(token), "updated_at": datetime.now(UTC)}
        )
        await self._write(updated, {"token_hash", "updated_at"})
        return updated, token

    async def delete(self, agent_id: str) -> None:
        found = _agent_id(agent_id)
        if await self._docdb.delete(Agent, {"id": found}) == 0:
            raise NotFoundError("Agent")
        for callback in self._deleted:
            try:
                await callback(str(found))
            except Exception:
                _log.exception("agent %s was deleted, but not all that follows was done", found)

    async def by_token(self, token: str) -> Agent | None:
        """The agent this token belongs to, or None."""
        return await self._docdb.get(Agent, filters={"token_hash": _hashed(token)})

    async def existing(self, agent_ids: Sequence[str]) -> list[str]:
        """Those of the ids that belong to an agent, in the order given."""
        valid = [ObjectId(one) for one in agent_ids if ObjectId.is_valid(one)]
        found = await self._docdb.get_many(Agent, filters={"id": {"$in": valid}})
        there = {str(agent.id) for agent in found}
        return [one for one in agent_ids if one in there]

    async def seen(self, agent: Agent, directory: str | None, client: str | None) -> None:
        """Write down that a request came from the agent, and what it said of itself.

        Written only when the directory or the client is not what is stored, or the time
        stored is old. It never raises: a request is not refused because this failed.
        """
        try:
            directory = directory[:_DIRECTORY_MAX_LENGTH] if directory else None
            client = client[:_CLIENT_MAX_LENGTH] if client else None
            now = datetime.now(UTC)
            if (
                agent.last_used_at is not None
                and now - agent.last_used_at <= _SEEN_EVERY
                and (agent.last_directory, agent.last_client) == (directory, client)
            ):
                return
            await self._docdb.update(
                Agent,
                {"id": agent.id},
                {"last_used_at": now, "last_directory": directory, "last_client": client},
            )
        except Exception:
            _log.exception("agent %s: its latest request could not be written down", agent.id)

    async def _check_name_free(self, agent: Agent) -> None:
        """Raise `ConflictError` if an agent other than this one has its name."""
        for other in await self.list_all():
            if other.id != agent.id and name_key(other.name) == name_key(agent.name):
                raise ConflictError(f"There is an agent called {other.name} already")

    async def _write(self, agent: Agent, fields: set[str]) -> None:
        """Write only these fields of the agent, so a request noted meanwhile is kept."""
        changes = agent.model_dump(include=fields)
        if await self._docdb.update(Agent, {"id": agent.id}, changes) == 0:
            raise NotFoundError("Agent")
