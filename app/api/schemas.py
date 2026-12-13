"""Pydantic request/response models for the API.

`CredentialIn` mirrors `app.durable.activities.RunAgentStepInput`'s
credential fields (same three kinds: api_key, subscription, local) — it
exists only to be forwarded into a `SwarmWorkflowInput` for one run. The
API never stores it: it's accepted on `RunCreate`, not on any `*Read`
response model, and `app.api.service` never writes it to the database.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.api.models import RunStatus


class AgentConfigIn(BaseModel):
    name: str
    model: str
    system_prompt: str
    tool_names: list[str] = Field(default_factory=list)
    max_tool_rounds: int = 5
    router_name: str | None = None


class SwarmDefinitionCreate(BaseModel):
    name: str
    description: str | None = None
    agents: list[AgentConfigIn] = Field(min_length=1)
    max_steps: int = 50


class SwarmDefinitionRead(BaseModel):
    id: str
    org_id: str
    name: str
    description: str | None
    agents: list[AgentConfigIn]
    max_steps: int
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class CredentialIn(BaseModel):
    """One of the three credential kinds `RunAgentStepInput.to_credential`
    understands. Required fields depend on `kind`; see its validator.
    """

    kind: Literal["api_key", "subscription", "local"]
    api_key: str | None = None
    subscription_provider: str | None = None
    access_token: str | None = None
    api_base: str | None = None

    @model_validator(mode="after")
    def _check_required_fields(self) -> "CredentialIn":
        if self.kind == "api_key" and not self.api_key:
            raise ValueError("api_key is required when kind='api_key'")
        if self.kind == "subscription" and not (self.subscription_provider and self.access_token):
            raise ValueError(
                "subscription_provider and access_token are required when kind='subscription'"
            )
        if self.kind == "local" and not self.api_base:
            raise ValueError("api_base is required when kind='local'")
        return self


class RunCreate(BaseModel):
    task: str
    credential: CredentialIn


class RunRead(BaseModel):
    id: str
    org_id: str
    swarm_id: str
    task: str
    status: RunStatus
    temporal_workflow_id: str | None
    result: str | None
    error: str | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
