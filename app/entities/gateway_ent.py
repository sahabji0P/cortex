"""
The gateway: what Cortex answers with as an MCP server, to the agents the user lets in.

An agent is known by the token each of its requests carries, and says where it is working
in the `Cortex-Directory` header. It is offered the tools of the connections open to it
there, and a call of one is passed on to that connection's server with what Cortex holds
to get in. Nothing is kept between two requests: a token, a connection and who it is open
to are each read again every time.
"""

from collections.abc import Mapping

from app.adapters.mcp_adp import McpResult
from app.adapters.mcp_gateway_adp import GatewayCaller, GatewayTool, McpGatewayAdapterClass
from app.entities.agent_ent import Agent, AgentEntityClass
from app.entities.connection_ent import AGENT_UNAVAILABLE, ConnectionEntityClass, clean_directory

__all__ = ["GATEWAY_PATH", "GatewayEntityClass"]

# Where the MCP server is served.
GATEWAY_PATH = "/v1/gateway/mcp"


class GatewayEntityClass:
    """Answers the gateway's requests: who is let in, which tools they see, their calls."""

    def __init__(
        self,
        *,
        agents: AgentEntityClass,
        connections: ConnectionEntityClass,
        server: McpGatewayAdapterClass,
    ) -> None:
        self._agents = agents
        self._connections = connections
        server.serve(self)

    async def admit(self, caller: GatewayCaller) -> bool:
        """Whether the request carries an agent's token."""
        return await self._agent(caller) is not None

    async def tools(self, caller: GatewayCaller) -> list[GatewayTool]:
        """The tools the caller's agent may use where it is. None if its token is no
        longer one: it may have stopped working since the request was let in."""
        agent = await self._agent(caller)
        if agent is None:
            return []
        directory = await self._seen(agent, caller)
        return await self._connections.tools_for_agent(str(agent.id), directory)

    async def call(
        self, caller: GatewayCaller, name: str, arguments: Mapping[str, object]
    ) -> McpResult:
        agent = await self._agent(caller)
        if agent is None:
            return AGENT_UNAVAILABLE
        directory = await self._seen(agent, caller)
        return await self._connections.call_for_agent(str(agent.id), directory, name, arguments)

    async def _agent(self, caller: GatewayCaller) -> Agent | None:
        return None if caller.token is None else await self._agents.by_token(caller.token)

    async def _seen(self, agent: Agent, caller: GatewayCaller) -> str | None:
        """Write down that the agent came, and give the directory it is working in."""
        directory = clean_directory(caller.directory)
        await self._agents.seen(agent, directory, caller.client)
        return directory
