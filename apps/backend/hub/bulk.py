import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Annotated, Any
from uuid import UUID, uuid4, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from .custom_fields import active_values, change_values, value_index
from .google import fingerprint, record, unique
from .models import HubError, Principal, Text, Workspace
from .records import Row, RowChange, WorkspaceRows
from .tasks import choice, tag_index, task_fields, task_view, update_links

TagList = Annotated[list[UUID], Field(max_length=100)]


class BulkChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status_key: Text | None = None
    priority_key: Text | None = None
    due_date: date | None = None
    add_tag_ids: TagList = Field(default_factory=list)
    remove_tag_ids: TagList = Field(default_factory=list)
    archived: StrictBool | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> "BulkChange":
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set - {"due_date"}):
            raise ValueError("変更内容を指定してください")
        if (len(set(self.add_tag_ids)) != len(self.add_tag_ids) or len(set(self.remove_tag_ids)) != len(self.remove_tag_ids)
                or set(self.add_tag_ids) & set(self.remove_tag_ids)):
            raise ValueError("タグの指定が重複しています")
        if not (self.model_fields_set - {"add_tag_ids", "remove_tag_ids"} or self.add_tag_ids or self.remove_tag_ids):
            raise ValueError("変更内容を指定してください")
        return self


class BulkPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_ids: Annotated[list[UUID], Field(min_length=1, max_length=100)]
    change: BulkChange

    @model_validator(mode="after")
    def unique_tasks(self) -> "BulkPreview":
        if len(set(self.task_ids)) != len(self.task_ids):
            raise ValueError("タスクIDが重複しています")
        return self


class BulkCommit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_token: Annotated[str, Field(min_length=1, max_length=128)]


@dataclass
class Preview:
    scope: tuple[str, str, str]
    data: BulkPreview
    timestamp: str
    expires: float
    digest: str
    token: str


def stale() -> HubError:
    return HubError("preview_stale", 409, "プレビューを取得し直してください")


def plan(store: WorkspaceRows, workspace: Workspace, data: BulkPreview, timestamp: str
         ) -> tuple[list[dict[str, Any]], list[RowChange], list[dict[str, str]]]:
    names = ["Tasks", "TaskDependencies", "Settings", "TaskTags", "CustomFields", "CustomValues"]
    action = data.change
    if action.add_tag_ids or action.remove_tag_ids:
        names.append("Tags")
    rows = store.read_rows(workspace, names)
    links = tag_index(rows["TaskTags"])
    custom = value_index(rows["CustomValues"])
    additions = {str(tag) for tag in action.add_tag_ids}
    removals = {str(tag) for tag in action.remove_tag_ids}
    for tag in additions | removals:
        definition = unique(rows["Tags"], "id", tag)
        if definition is None or (tag in additions and definition.get("archived_at")):
            raise HubError("not_found", 404, "タグが見つかりません")
    changes: list[RowChange] = []
    result = []
    errors = []
    for task_id in data.task_ids:
        identifier = str(task_id)
        task = unique(rows["Tasks"], "id", identifier)
        if task is None:
            errors.append({"id": identifier, "code": "not_found"})
            continue
        current_links = links.get(identifier, {})
        current_values = custom.get(identifier, {})
        try:
            view = task_view(workspace, task, rows["Tasks"], rows["TaskDependencies"], current_links,
                             active_values(current_values))
            values = task_fields(task)
            if action.status_key is not None:
                status = choice(rows["Settings"], "statuses", action.status_key)
                values.update(status_key=action.status_key, completed_at=(values["completed_at"] or timestamp)
                              if status["completed"] else None)
            if action.priority_key is not None:
                choice(rows["Settings"], "priorities", action.priority_key)
                values["priority_key"] = action.priority_key
            if "due_date" in action.model_fields_set:
                values["due_date"] = action.due_date.isoformat() if action.due_date else None
            if action.archived is not None:
                values["archived_at"] = (values["archived_at"] or timestamp) if action.archived else None
            change_values(workspace, task_id, current_values, {}, rows["CustomFields"], bool(values["archived_at"]))
            tags = sorted((set(view["tag_ids"]) | additions) - removals)
            if len(tags) > 100:
                raise HubError("invalid_input", 422, "タグ数の上限を超えています")
            tag_changes = update_links(task_id, current_links, [UUID(tag) for tag in tags], rows.get("Tags", []))
            before = {key: view[key] for key in values if values[key] != view[key]}
            after = {key: values[key] for key in before}
            if tag_changes:
                before["tag_ids"], after["tag_ids"] = view["tag_ids"], tags
            if after:
                changes.append(("Tasks", record(values, identifier, task), task))
                changes.extend(tag_changes)
            result.append({"id": identifier, "etag": view["etag"], "before": before, "after": after})
        except HubError as exc:
            errors.append({"id": identifier, "code": exc.code})
    return result, changes, errors


class BulkTasks:
    def __init__(self) -> None:
        self.secret = secrets.token_bytes(32)
        self.pending: dict[str, Preview] = {}

    def preview(self, store: WorkspaceRows, workspace: Workspace, actor: Principal, data: BulkPreview,
                key: str) -> dict[str, Any]:
        wall = time.time()
        self.pending = {k: v for k, v in self.pending.items() if v.expires > wall}
        scope = (actor.environment, str(actor.user.id), str(workspace.id))
        slot = fingerprint([*scope, key])
        request = fingerprint(data.model_dump(mode="json", exclude_unset=True))
        old = self.pending.get(slot)
        if old and fingerprint(old.data.model_dump(mode="json", exclude_unset=True)) != request:
            raise HubError("conflict", 409, "再送時は元の入力を使用してください")
        timestamp = old.timestamp if old else datetime.fromtimestamp(wall, UTC).isoformat()
        rows, _, errors = plan(store, workspace, data, timestamp)
        digest = fingerprint(rows)
        if old and (digest != old.digest or errors):
            raise stale()
        if errors:
            return {"preview_token": None, "expires_at": None, "rows": rows, "errors": errors}
        if not old:
            if len(self.pending) >= 4096:
                raise HubError("rate_limited", 429, "しばらくしてから再試行してください")
            nonce = uuid4().hex
            signature = hmac.digest(self.secret, f"{slot}.{nonce}.{request}.{digest}".encode(), hashlib.sha256).hex()
            old = Preview(scope, data, timestamp, wall + 600, digest, nonce + "." + signature)
            self.pending[slot] = old
        return {"preview_token": old.token, "expires_at": datetime.fromtimestamp(old.expires, UTC).isoformat(),
                "rows": rows, "errors": []}

    def commit(self, store: WorkspaceRows, workspace: Workspace, actor: Principal, token: str, key: str) -> dict[str, Any]:
        operation = uuid5(workspace.id, f"{actor.user.id}/tasks/bulk/commit/{key}")
        request = fingerprint(token)
        logs = store.read_rows(workspace, ["ActivityLogs"])["ActivityLogs"]
        replay = unique(logs, "operation_id", str(operation))
        if replay:
            if replay["request_hash"] != request:
                raise HubError("conflict", 409, "再送時は元の入力を使用してください")
            return json.loads(str(replay["result_refs"]))
        if not token.isascii() or any(row.get("action") == "bulk_commit" and row.get("request_hash") == request for row in logs):
            raise stale()
        for preview in self.pending.values():
            if not hmac.compare_digest(token, preview.token):
                continue
            if preview.expires <= time.time():
                raise stale()
            break
        else:
            raise stale()
        if preview.scope != (actor.environment, str(actor.user.id), str(workspace.id)):
            raise stale()
        try:
            rows, changes, errors = plan(store, workspace, preview.data, preview.timestamp)
        except HubError:
            raise stale() from None
        if errors or fingerprint(rows) != preview.digest or preview.expires <= time.time():
            raise stale()
        result = {"updated_ids": [row["id"] for row in rows if row["after"]], "rejected": []}
        event = record({"operation_id": str(operation), "actor_id": str(actor.user.id), "source": actor.source,
                        "entity_type": "task", "action": "bulk_commit", "request_hash": request,
                        "result_refs": json.dumps(result)})
        for row in rows:
            if row["after"]:
                audit = record({"operation_id": str(uuid5(operation, row["id"])), "actor_id": str(actor.user.id),
                                "source": actor.source, "entity_type": "task", "entity_id": row["id"],
                                "action": "bulk_update", "before": json.dumps(row["before"]),
                                "after": json.dumps(row["after"]), "result_refs": json.dumps({"operation_id": str(operation)})})
                changes.append(("ActivityLogs", audit, None))
        try:
            store.save_rows(workspace, changes, event)
        except HubError as exc:
            if exc.code == "conflict":
                raise stale() from None
            raise
        return result
