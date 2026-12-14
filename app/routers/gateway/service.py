from functools import cache
from typing import Annotated

from fastapi import Depends

from app.entities import EntitiesRegistry
from app.entities.agent_ent import Agent, AgentEntityClass
from app.routers.gateway.models import GatewayModels


class GatewayServiceV1Class:
    def __init__(self, agents: AgentEntityClass | None = None) -> None:
        # Tests hand in their own. The app uses the one the registry made at startup.
        self.agents = EntitiesRegistry.Agents if agents is None else agents

    @staticmethod
    def _agent_out(agent: Agent) -> GatewayModels.V1.Output.Agent:
        return GatewayModels.V1.Output.Agent(
            id=str(agent.id),
            name=agent.name,
            last_used_at=agent.last_used_at,
            last_directory=agent.last_directory,
            last_client=agent.last_client,
            created_at=agent.created_at,
            updated_at=agent.updated_at,
        )

    def _with_token(self, agent: Agent, token: str) -> GatewayModels.V1.Output.AgentWithToken:
        return GatewayModels.V1.Output.AgentWithToken(
            **self._agent_out(agent).model_dump(), token=token
        )

    async def create_agent(
        self, payload: GatewayModels.V1.Input.CreateAgent
    ) -> GatewayModels.V1.Output.AgentWithToken:
        return self._with_token(*await self.agents.create(payload.name))

    async def list_agents(self) -> list[GatewayModels.V1.Output.Agent]:
        return [self._agent_out(one) for one in await self.agents.list_all()]

    async def rename_agent(
        self, agent_id: str, payload: GatewayModels.V1.Input.RenameAgent
    ) -> GatewayModels.V1.Output.Agent:
        return self._agent_out(await self.agents.rename(agent_id, payload.name))

    async def new_token(self, agent_id: str) -> GatewayModels.V1.Output.AgentWithToken:
        return self._with_token(*await self.agents.new_token(agent_id))

    async def delete_agent(self, agent_id: str) -> None:
        await self.agents.delete(agent_id)


# Cached, so every request gets the one service.
@cache
def get_gateway_service_v1() -> GatewayServiceV1Class:
    return GatewayServiceV1Class()


class GatewayServiceRegistry:
    type V1 = Annotated[GatewayServiceV1Class, Depends(get_gateway_service_v1)]
