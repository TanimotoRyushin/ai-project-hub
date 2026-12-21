import json
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .google import fingerprint, record, unique
from .models import HubError, Principal, Text, Workspace
from .records import Row, WorkspaceRows
from .schema import WORKSPACE_TABS

Status = Literal["planned", "active", "completed", "paused"]
Paragraph = Annotated[str, Field(max_length=8000)]
Items = Annotated[list[Text], Field(max_length=100)]
# Fields rendered into the Overview and Instructions Docs.
PROJECTED = ("name", "summary", "background", "purpose", "goals", "tech_stack", "status", "start_date",
             "target_end_date", "instructions")


class CreateProject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text
    summary: Paragraph = ""
    background: Paragraph = ""
    purpose: Paragraph = ""
    goals: Items = []
    tech_stack: Items = []
    status: Status = "active"
    start_date: date | None = None
    target_end_date: date | None = None
    instructions: Paragraph = ""


class PatchProject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text | None = None
    summary: Paragraph | None = None
    background: Paragraph | None = None
    purpose: Paragraph | None = None
    goals: Items | None = None
    tech_stack: Items | None = None
    status: Status | None = None
    start_date: date | None = None
    target_end_date: date | None = None
    instructions: Paragraph | None = None
    archived_at: datetime | None = None

    @model_validator(mode="after")
    def validate_patch(self) -> "PatchProject":
        required = self.model_fields_set - {"archived_at", "start_date", "target_end_date"}
        if not self.model_fields_set or any(getattr(self, key) is None for key in required):
            raise ValueError("更新項目を確認してください")
        if self.archived_at and self.archived_at.utcoffset() is None:
            raise ValueError("タイムゾーンを指定してください")
        return self


def project_fields(row: Row) -> Row:
    values = {key: row.get(key) for key in WORKSPACE_TABS["Projects"][5:]}
    for key in ("summary", "background", "purpose", "instructions"):
        if values[key] is None:
            values[key] = ""
    return values


def project_view(workspace: Workspace, row: Row) -> dict[str, Any]:
    values = project_fields(row)
    if fingerprint(values) != row.get("content_hash"):
        raise HubError("conflict", 409, "プロジェクトが直接編集されています")
    etag = fingerprint([str(workspace.id), "Projects", row["id"], row["version"], row["content_hash"]])
    return {**row, **values, "goals": json.loads(str(values["goals"])),
            "tech_stack": json.loads(str(values["tech_stack"])), "etag": f'"{etag}"'}


def write_project(store: WorkspaceRows, workspace: Workspace, actor: Principal, data: CreateProject | PatchProject,
                  key: str | None, project_id: UUID | None, match: str | None) -> dict[str, Any]:
    creating = isinstance(data, CreateProject)
    rows = store.read_rows(workspace, ["Projects", "ActivityLogs"] if creating else ["Projects"])
    incoming = data.model_dump(mode="json", exclude_unset=not creating)
    request_hash = fingerprint(incoming)
    previous = None
    if creating:
        operation = uuid5(workspace.id, f"{actor.user.id}/projects/{key}")
        replay = unique(rows["ActivityLogs"], "operation_id", str(operation))
        if replay:
            if replay["request_hash"] != request_hash:
                raise HubError("conflict", 409, "再送時は元の入力を使用してください")
            return json.loads(str(replay["result_refs"]))
        project_id = uuid5(operation, "project")
        values = dict.fromkeys(WORKSPACE_TABS["Projects"][5:])
        values["projection_status"] = "pending"
    else:
        assert project_id is not None
        previous = unique(rows["Projects"], "id", str(project_id))
        if previous is None:
            raise HubError("not_found", 404, "プロジェクトが見つかりません")
        if not match:
            raise HubError("precondition_required", 428, "If-Match が必要です")
        if project_view(workspace, previous)["etag"] != match:
            raise HubError("conflict", 409, "プロジェクトが更新されています")
        operation = uuid5(project_id, match)
        values = project_fields(previous)
    for column in ("goals", "tech_stack"):
        if column in incoming:
            incoming[column] = json.dumps(incoming[column], ensure_ascii=False)
    if not creating and any(values.get(key) != value for key, value in incoming.items() if key in PROJECTED):
        values["projection_status"] = "pending"
    values.update(incoming)
    if values["start_date"] and values["target_end_date"] and values["start_date"] > values["target_end_date"]:
        raise HubError("invalid_input", 422, "目標日は開始日以降を指定してください")
    row = record(values, str(project_id), previous)
    view = project_view(workspace, row)
    result = {"id": str(operation), "workspace_id": str(workspace.id), "state": "ready",
              "progress": "ready", "result_refs": {"project_id": str(project_id)}, "errors": []} if creating else view
    event = record({"operation_id": str(operation), "actor_id": str(actor.user.id), "source": actor.source,
                    "entity_type": "project", "entity_id": row["id"], "project_id": row["id"],
                    "action": "create" if creating else "update", "request_hash": request_hash,
                    "result_refs": json.dumps(result) if creating else None})
    store.save_rows(workspace, [("Projects", row, previous)], event)
    return result
