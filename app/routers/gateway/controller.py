from fastapi import APIRouter, Response

from app.routers.gateway.models import GatewayModels
from app.routers.gateway.service import GatewayServiceRegistry

# No sign-in, like the gems routes: this backend has one user for now.
router = APIRouter(prefix="/v1/gateway", tags=["gateway"])


@router.get("/agents")
async def list_agents(
    service: GatewayServiceRegistry.V1,
) -> list[GatewayModels.V1.Output.Agent]:
    """Every agent, in the order they were added."""
    return await service.list_agents()


@router.post("/agents", status_code=201)
async def create_agent(
    payload: GatewayModels.V1.Input.CreateAgent,
    service: GatewayServiceRegistry.V1,
) -> GatewayModels.V1.Output.AgentWithToken:
    """Add an agent. Its token is in this answer and is never sent again.

    A 409 for a name another agent has.
    """
    return await service.create_agent(payload)


@router.patch("/agents/{agent_id}")
async def rename_agent(
    agent_id: str,
    payload: GatewayModels.V1.Input.RenameAgent,
    service: GatewayServiceRegistry.V1,
) -> GatewayModels.V1.Output.Agent:
    return await service.rename_agent(agent_id, payload)


@router.post("/agents/{agent_id}/token")
async def new_token(
    agent_id: str, service: GatewayServiceRegistry.V1
) -> GatewayModels.V1.Output.AgentWithToken:
    """Give the agent a new token. The one it had stops working at once."""
    return await service.new_token(agent_id)


@router.delete("/agents/{agent_id}", status_code=204)
async def delete_agent(agent_id: str, service: GatewayServiceRegistry.V1) -> Response:
    await service.delete_agent(agent_id)
    return Response(status_code=204)
