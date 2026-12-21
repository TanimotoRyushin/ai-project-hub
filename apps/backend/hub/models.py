from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, PrivateAttr, StringConstraints, field_validator

Role = Literal["owner", "admin", "member", "viewer"]
Provisioning = Literal["pending", "ready", "needs_repair"]
Resource = Literal["drive_folder_id", "management_sheet_id"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class CreateWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Text
    timezone: Text = "Asia/Tokyo"
    icon: Text = "folder"
    theme_color: Annotated[str, StringConstraints(pattern=r"^#[0-9A-Fa-f]{6}$")] = "#475569"
    instructions: Annotated[str, StringConstraints(max_length=8000)] = ""

    @field_validator("timezone")
    @classmethod
    def require_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("有効な IANA タイムゾーンを指定してください") from exc
        return value


class User(BaseModel):
    id: UUID
    display_name: str
    active: bool = True


class Principal(BaseModel):
    environment: str
    user: User
    source: Literal["rest", "mcp"]
    scopes: frozenset[str] = frozenset()


class Workspace(CreateWorkspace):
    _revision: int | None = PrivateAttr(default=None)
    id: UUID
    enabled: bool = True
    provisioning: Provisioning = "pending"
    drive_folder_id: str | None = None
    management_sheet_id: str | None = None


class WorkspaceSummary(Workspace):
    role: Role


class Membership(BaseModel):
    workspace_id: UUID
    user_id: UUID
    role: Role
    active: bool = True


class Operation(BaseModel):
    id: UUID
    workspace_id: UUID
    actor_id: UUID
    request_hash: str
    state: Provisioning = "pending"
    progress: str = "awaiting_storage"
    attempted: Resource | None = None
    result_refs: dict[Resource, str] = {}
    errors: list[str] = []

    def public(self) -> dict[str, object]:
        return self.model_dump(mode="json", exclude={"actor_id", "request_hash", "attempted"})


class HubError(Exception):
    def __init__(self, code: str, status: int, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message
        self.retry_after = retry_after


class StorageUnavailable(Exception):
    """A storage read or write could not be confirmed."""
