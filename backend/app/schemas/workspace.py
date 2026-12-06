"""Pydantic schemas for workspace API requests and responses."""

from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import (
    BaseModel,
    Field,
    computed_field,
    field_serializer,
    field_validator,
)

from app.services.pipeline import FIRST_AGENT_STAGE


WorkspaceScenario = Literal[
    "velocity_saas",
    "atlas_enterprise",
    "beacon_analytics",
    "meridian_data",
    "custom",
    "random",
]


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scenario: WorkspaceScenario
    industry: Optional[str] = Field(default=None, max_length=80)
    customer_count: Optional[int] = Field(default=None, ge=100, le=10000)
    # NumPy's generator takes a non-negative seed; 32 bits also fits SQLite.
    seed: Optional[int] = Field(default=None, ge=0, le=2**32 - 1)
    churn_rate: Optional[float] = Field(default=None, ge=0.05, le=0.30)
    include_outage: Optional[bool] = None
    scenario_description: Optional[str] = Field(default=None, max_length=500)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        """Strip incidental whitespace and reject blank workspace names."""
        normalized = value.strip()
        if not normalized:
            raise ValueError("Workspace name is required")
        return normalized


class OwnerAccessCreate(BaseModel):
    passcode: str = Field(min_length=8, max_length=128)
    # One-time code written to the server log while owner access is unset.
    setup_code: str = Field(min_length=1, max_length=64)

    @field_validator("passcode")
    @classmethod
    def normalize_passcode(cls, value: str) -> str:
        """Strip incidental whitespace and reject blank owner passcodes."""
        normalized = value.strip()
        if not normalized:
            raise ValueError("Owner passcode is required")
        if len(normalized) < 8:
            raise ValueError("Owner passcode must be at least 8 characters")
        return normalized


class OwnerAccessStatusResponse(BaseModel):
    mode: Literal["deployment_token", "owner_passcode", "setup_required"]
    setup_required: bool
    owner_access_enabled: bool


class WorkspaceResponse(BaseModel):
    id: str
    name: str
    company_name: str
    scenario: str
    industry: str
    customer_count: int
    status: str
    current_stage: Optional[str] = None
    stage_index: Optional[int] = None
    total_stages: Optional[int] = None
    created_at: datetime
    completed_at: Optional[datetime] = None
    generation_started_at: Optional[datetime] = None
    error_message: Optional[str] = None
    pipeline_warnings: Optional[str] = None

    model_config = {"from_attributes": True}

    @field_serializer("created_at", "completed_at", "generation_started_at")
    def _serialize_utc(self, value: Optional[datetime]) -> Optional[str]:
        """Emit ISO-8601 with an explicit UTC marker.

        SQLite returns naive datetimes, stored as UTC. A browser's
        `new Date(...)` reads a timestamp without a zone as local time, which
        would shift the elapsed-time counter by the viewer's UTC offset, so
        naive values are marked as UTC with a trailing "Z".
        """
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    @computed_field
    @property
    def user_message(self) -> Optional[str]:
        """Human-readable lifecycle message for the frontend."""
        if self.status != "failed" or not self.error_message:
            return None
        msg = self.error_message
        if self.cancelled:
            return "Setup was cancelled. You can start it again."
        if msg.startswith("Timeout"):
            return "This workspace took too long to set up. You can try again."
        if msg.startswith("Workspace data was pruned"):
            return "This workspace's data was cleared to free storage space. You can set it up again."
        if self.stage_index and self.stage_index < FIRST_AGENT_STAGE:
            return "Something went wrong while generating company data. You can try again."
        return "Something went wrong while setting up this workspace. You can try again."

    @computed_field
    @property
    def cancelled(self) -> bool:
        """Whether a failed setup was stopped on request rather than broken."""
        return self.status == "failed" and (self.error_message or "").startswith("GenerationCancelled")

    @computed_field
    @property
    def health(self) -> str:
        """'degraded' when a ready workspace finished with pipeline warnings."""
        return "degraded" if self.status == "ready" and self.pipeline_warnings else "ok"


class WorkspaceListResponse(BaseModel):
    workspaces: list[WorkspaceResponse]
    total: int


class WorkspaceCreateResponse(WorkspaceResponse):
    access_token: str


class WorkspaceAccessTokenResponse(BaseModel):
    workspace_id: str
    access_token: str


class ScenarioResponse(BaseModel):
    key: str
    company_name: str
    industry: str
    customer_count: int
    description: str
    churn_rate: float
    profile: str


class WorkspaceImportResponse(WorkspaceCreateResponse):
    # What the import could not provide, such as a table that was not uploaded.
    notes: list[str] = []


class ImportColumnSpec(BaseModel):
    name: str
    type: Literal["text", "date", "timestamp", "number", "integer", "flag"]
    required: bool
    description: str


class ImportTableSpec(BaseModel):
    table: str
    file: str
    required: bool
    description: str
    columns: list[ImportColumnSpec]
