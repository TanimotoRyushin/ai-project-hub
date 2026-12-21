import json
import unicodedata
from datetime import datetime
from typing import Annotated
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from .google import fingerprint, record, unique
from .models import HubError, Principal, Text, Workspace

from .records import Row, WorkspaceRows

Color = Annotated[str, StringConstraints(pattern=r"^#[0-9A-Fa-f]{6}$")]


class CreateTag(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text
    color: Color = "#475569"


class PatchTag(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text | None = None
    color: Color | None = None
    archived_at: datetime | None = None

    @model_validator(mode="after")
    def validate_patch(self) -> "PatchTag":
        if not self.model_fields_set or any(getattr(self, k) is None for k in self.model_fields_set - {"archived_at"}):
            raise ValueError("更新項目を確認してください")
        if self.archived_at and self.archived_at.utcoffset() is None:
            raise ValueError("タイムゾーンを指定してください")
        return self


def normalized(name: str) -> str:
    return unicodedata.normalize("NFKC", name).strip().casefold()


def fields(row: Row) -> Row:
    return {key: row.get(key) for key in ("name", "color", "archived_at")}


def public(workspace: Workspace, row: Row) -> Row:
    if fingerprint(fields(row)) != row.get("content_hash"):
        raise HubError("conflict", 409, "タグが直接編集されています")
    etag = fingerprint([str(workspace.id), "Tags", row["id"], row["version"], row["content_hash"]])
    return {**row, "etag": f'"{etag}"'}


def write_tag(store: WorkspaceRows, workspace: Workspace, actor: Principal, data: CreateTag | PatchTag,
              key: str | None = None, tag_id: UUID | None = None, match: str | None = None) -> Row:
    creating = isinstance(data, CreateTag)
    rows = store.read_rows(workspace, ["Tags", "ActivityLogs"] if creating else ["Tags"])
    previous = None
    request_hash = fingerprint(data.model_dump(mode="json", exclude_unset=False))
    if creating:
        operation = uuid5(workspace.id, f"{actor.user.id}/tags/{key}")
        replay = unique(rows["ActivityLogs"], "operation_id", str(operation))
        if replay:
            if replay["request_hash"] != request_hash:
                raise HubError("conflict", 409, "再送時は元の入力を使用してください")
            return json.loads(str(replay["after"]))
        values = fields(data.model_dump())
    else:
        previous = unique(rows["Tags"], "id", str(tag_id))
        if previous is None:
            raise HubError("not_found", 404, "タグが見つかりません")
        if not match:
            raise HubError("precondition_required", 428, "If-Match が必要です")
        if public(workspace, previous)["etag"] != match:
            raise HubError("conflict", 409, "タグが更新されています")
        operation = uuid5(tag_id, match)
        values = fields(previous) | data.model_dump(mode="json", exclude_unset=True)
    for row in rows["Tags"]:
        if row != previous and normalized(str(row["name"])) == normalized(str(values["name"])):
            raise HubError("conflict", 409, "同じ名前のタグが存在します")
    item = record(values, str(tag_id or operation), previous)
    response = public(workspace, item)
    event = record({"operation_id": str(operation), "actor_id": str(actor.user.id), "source": actor.source,
                    "entity_type": "tag", "entity_id": item["id"], "action": "create" if creating else "update",
                    "before": json.dumps(previous) if previous else None, "after": json.dumps(response),
                    "request_hash": request_hash})
    store.save_rows(workspace, [("Tags", item, previous)], event)
    return response
