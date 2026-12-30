from datetime import datetime

from pydantic import BaseModel

from app.entities.agent_ent import AgentName


class GatewayModels:
    class V1:
        class Input:
            class CreateAgent(BaseModel):
                name: AgentName

            class RenameAgent(BaseModel):
                name: AgentName

        class Output:
            class Agent(BaseModel):
                """One program let in to the gateway. Nothing of its token is here."""

                id: str
                name: str
                # When its latest request came, the directory that request named, and
                # what the program called itself. Each null until it is said.
                last_used_at: datetime | None
                last_directory: str | None
                last_client: str | None
                created_at: datetime
                updated_at: datetime

            class AgentWithToken(Agent):
                # Sent only when the token is made: it is not kept, so it is not sent again.
                token: str
