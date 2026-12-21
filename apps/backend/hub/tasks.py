import json
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, field_validator, model_validator

from .custom_fields import active_values, change_values, value_index
from .google import fingerprint, now, record, unique
from .models import HubError, Principal, StorageUnavailable, Text, Workspace
from .records import Row, RowChange, WorkspaceRows
from .schema import WORKSPACE_TABS


TaskAction = Literal["complete", "reopen"]


class TaskFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: UUID | None = None
    parent_id: UUID | None = None
    status_key: Text | None = None
    priority_key: Text | None = None
    due_date: date | None = None
    estimate_minutes: Annotated[int, Field(strict=True, ge=0)] | None = None

    custom_values: Annotated[dict[UUID, JsonValue], Field(max_length=100)] = Field(default_factory=dict)
    tag_ids: Annotated[list[UUID], Field(max_length=100)] = Field(default_factory=list)

    @field_validator("tag_ids")
    @classmethod
    def unique_tags(cls, value: list[UUID]) -> list[UUID]:
        if len(value) != len(set(value)):
            raise ValueError("タグIDが重複しています")
        return sorted(value)


class CreateTask(TaskFields):
    title: Text
    description: Annotated[str, Field(max_length=8000)] = ""


class PatchTask(TaskFields):
    title: Text | None = None
    description: Annotated[str, Field(max_length=8000)] | None = None
    archived_at: datetime | None = None

    @model_validator(mode="after")
    def validate_patch(self) -> "PatchTask":
        required = self.model_fields_set & {"title", "description", "status_key", "priority_key"}
        if not self.model_fields_set or any(getattr(self, k) is None for k in required):
            raise ValueError("更新項目を確認してください")
        if self.archived_at and self.archived_at.utcoffset() is None:
            raise ValueError("タイムゾーンを指定してください")
        return self


def task_fields(row: Row) -> Row:
    values = {key: row.get(key) for key in WORKSPACE_TABS["Tasks"][5:]}
    if values["description"] is None:
        values["description"] = ""
    return values


def tag_index(rows: list[Row]) -> dict[str, dict[str, Row]]:
    result: dict[str, dict[str, Row]] = {}
    for row in rows:
        values = {key: row.get(key) for key in ("task_id", "tag_id", "archived_at")}
        if fingerprint(values) != row.get("content_hash"):
            raise HubError("conflict", 409, "タスクのタグが直接編集されています")
        links = result.setdefault(str(row["task_id"]), {})
        tag = str(row["tag_id"])
        if tag in links:
            raise StorageUnavailable()
        links[tag] = row
    return result


def update_links(task_id: UUID, links: dict[str, Row], desired: list[UUID], tags: list[Row]) -> list[RowChange]:
    desired_ids = {str(tag) for tag in desired}
    active = {key for key, row in links.items() if not row.get("archived_at")}
    changes: list[RowChange] = []
    for tag_id in sorted(active ^ desired_ids):
        previous = links.get(tag_id)
        adding = tag_id in desired_ids
        if adding:
            tag = unique(tags, "id", tag_id)
            if tag is None or tag.get("archived_at"):
                raise HubError("not_found", 404, "タグが見つかりません")
        values = {"task_id": str(task_id), "tag_id": tag_id, "archived_at": None if adding else now()}
        identifier = str(previous["id"]) if previous else str(uuid5(task_id, f"tag/{tag_id}"))
        item = record(values, identifier, previous)
        changes.append(("TaskTags", item, previous))
    return changes


def checked_fields(row: Row) -> Row:
    values = task_fields(row)
    if fingerprint(values) != row.get("content_hash"):
        raise HubError("conflict", 409, "タスクが直接編集されています")
    return values


def task_view(workspace: Workspace, row: Row, tasks: list[Row], dependencies: list[Row],
              links: dict[str, Row], custom: dict[str, Any]) -> dict[str, Any]:
    values = checked_fields(row)
    children = [t for t in tasks if t.get("parent_id") == row["id"] and not t.get("archived_at")]
    required = {d["prerequisite_id"] for d in dependencies if d.get("successor_id") == row["id"] and not d.get("archived_at")}
    completed = {t["id"] for t in tasks if t.get("completed_at") and not t.get("archived_at")}
    tags = sorted(key for key, link in links.items() if not link.get("archived_at"))
    revision = [str(workspace.id), "Tasks", row["id"], row["version"], row["content_hash"]]
    if tags:
        revision.append(fingerprint(tags))
    if custom:
        revision.append(fingerprint(custom))
    etag = fingerprint(revision)
    return {**row, **values, "custom_values": custom, "tag_ids": tags, "etag": f'"{etag}"', "ready": not row.get("archived_at") and not row.get("completed_at") and required <= completed,
            "child_progress": {"total": len(children), "completed": sum(bool(t.get("completed_at")) for t in children)}}


def choices(settings: list[Row], group: str) -> list[dict[str, Any]]:
    entry = unique(settings, "key", group)
    if entry is None:
        raise StorageUnavailable()
    try:
        options = json.loads(str(entry["value"]))
        if not isinstance(options, list) or not all(isinstance(item, dict) for item in options):
            raise StorageUnavailable()
        return options
    except (ValueError, TypeError, KeyError):
        raise StorageUnavailable() from None


class TaskOption(BaseModel):
    model_config = ConfigDict(strict=True)
    key: Annotated[str, Field(min_length=1, max_length=120)]
    label: Text
    color: Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
    order: int
    default: bool

    @field_validator("key")
    @classmethod
    def validate_key(cls, key: str) -> str:
        if key.strip() != key:
            raise ValueError("状態または優先度のキーが不正です")
        return key


class TaskStatus(TaskOption):
    completed: bool


class WorkspaceSettings(BaseModel):
    statuses: list[TaskStatus]
    priorities: list[TaskOption]

    @model_validator(mode="after")
    def validate_options(self) -> "WorkspaceSettings":
        for group in (self.statuses, self.priorities):
            if len({option.key for option in group}) != len(group) or sum(option.default for option in group) != 1:
                raise ValueError("キーは一意、既定値は各1件にしてください")
            group.sort(key=lambda option: option.order)
        return self


def task_settings(rows: list[Row]) -> WorkspaceSettings:
    try:
        return WorkspaceSettings.model_validate({
            "statuses": choices(rows, "statuses"), "priorities": choices(rows, "priorities"),
        })
    except ValidationError:
        raise HubError("invalid_settings", 409, "状態と優先度の設定を確認してください") from None


def choice(settings: list[Row], group: str, key: object) -> dict[str, Any]:
    try:
        matches = [item for item in choices(settings, group) if (item["key"] == key if key is not None else item["default"])]
    except (ValueError, TypeError, KeyError):
        raise StorageUnavailable() from None
    if len(matches) != 1:
        if key is None:
            raise StorageUnavailable()
        raise HubError("invalid_input", 422, "状態または優先度を確認してください")
    return matches[0]


def validate_links(values: Row, task_id: str, rows: dict[str, list[Row]]) -> None:
    project_id = values["project_id"]
    if project_id:
        project = unique(rows["Projects"], "id", str(project_id))
        if not project or project.get("archived_at"):
            raise HubError("not_found", 404, "プロジェクトが見つかりません")
    seen = {task_id}
    parent_id = values["parent_id"]
    while parent_id:
        if parent_id in seen:
            raise HubError("conflict", 409, "親子関係が循環しています")
        seen.add(str(parent_id))
        parent = unique(rows["Tasks"], "id", str(parent_id))
        if not parent or parent.get("archived_at"):
            raise HubError("not_found", 404, "親タスクが見つかりません")
        parent_id = parent.get("parent_id")


def transition_status(settings: list[Row], action: TaskAction, previous: Row) -> str:
    if previous.get("archived_at"):
        raise HubError("conflict", 409, "アーカイブしたタスクは先に復元してください")
    completing = action == "complete"
    if bool(previous.get("completed_at")) == completing:
        raise HubError("conflict", 409, "すでに指定された状態です。一覧を再取得してください")
    options = choices(settings, "statuses")
    targets = [item for item in options if item.get("completed") is completing
               and (completing or item.get("default") is True)]
    key = targets[0].get("key") if len(targets) == 1 else None
    if not isinstance(key, str) or not key or key != key.strip() or len(key) > 120:
        raise HubError("conflict", 409, "完了状態と既定の未完了状態をそれぞれ1つ設定してください")
    if sum(item.get("key") == key for item in options) != 1:
        raise HubError("conflict", 409, "状態のキーが重複しています")
    return key


def write_task(store: WorkspaceRows, workspace: Workspace, actor: Principal, data: CreateTask | PatchTask | TaskAction,
               key: str | None, task_id: UUID | None, match: str | None) -> dict[str, Any]:
    creating = isinstance(data, CreateTask)
    action = data if isinstance(data, str) else ("create" if creating else "update")
    names = ["Tasks", "TaskDependencies", "Settings", "TaskTags", "CustomFields", "CustomValues"]
    if isinstance(data, str):
        if not match:
            raise HubError("precondition_required", 428, "If-Match が必要です")
        body = {"task_id": str(task_id), "action": data, "etag": match}
    else:
        if creating or data.model_fields_set & {"parent_id", "project_id"}:
            names.append("Projects")
        if data.tag_ids:
            names.append("Tags")
        body = data.model_dump(mode="json", exclude_unset=not creating)
        if creating and not data.tag_ids:
            body.pop("tag_ids", None)
        if creating and not data.custom_values:
            body.pop("custom_values", None)
    request_hash = fingerprint(body)
    if not isinstance(data, PatchTask):
        if not key:
            raise HubError("precondition_required", 428, "Idempotency-Key が必要です")
        names.append("ActivityLogs")
    rows = store.read_rows(workspace, names)
    tasks = rows["Tasks"]
    if not isinstance(data, PatchTask):
        route = "tasks" if creating else f"task-actions/{task_id}/{action}"
        operation = uuid5(workspace.id, f"{actor.user.id}/{route}/{key}")
        replay = unique(rows["ActivityLogs"], "operation_id", str(operation))
        if replay:
            if replay["request_hash"] != request_hash:
                raise HubError("conflict", 409, "再送時は元の入力を使用してください")
            result = json.loads(str(replay["after"]))
            result.setdefault("tag_ids", [])
            result.setdefault("custom_values", {})
            return result
    custom_index = value_index(rows["CustomValues"])
    index = tag_index(rows["TaskTags"])
    previous = None
    if isinstance(data, CreateTask):
        task_id = operation
        values = task_fields(data.model_dump(mode="json"))
    else:
        assert task_id is not None
        previous = unique(tasks, "id", str(task_id))
        if previous is None:
            raise HubError("not_found", 404, "タスクが見つかりません")
        if not match:
            raise HubError("precondition_required", 428, "If-Match が必要です")
        if task_view(workspace, previous, tasks, rows["TaskDependencies"], index.get(str(task_id), {}),
                     active_values(custom_index.get(str(task_id), {})))["etag"] != match:
            raise HubError("conflict", 409, "タスクが更新されています")
        if isinstance(data, str):
            data = PatchTask(status_key=transition_status(rows["Settings"], data, previous))
        else:
            operation = uuid5(task_id, match)
        values = task_fields(previous) | data.model_dump(mode="json", exclude_unset=True, exclude={"tag_ids", "custom_values"})
    if creating or data.model_fields_set & {"parent_id", "project_id"}:
        validate_links(values, str(task_id), rows)
    status = choice(rows["Settings"], "statuses", values["status_key"])
    values["status_key"] = status["key"]
    values["priority_key"] = choice(rows["Settings"], "priorities", values["priority_key"])["key"]
    values["completed_at"] = (values["completed_at"] or now()) if status["completed"] else None
    item = record(values, str(task_id), previous)
    links = index.get(str(task_id), {}).copy()
    changes: list[RowChange] = [("Tasks", item, previous)]
    if "tag_ids" in data.model_fields_set:
        for change in update_links(task_id, links, data.tag_ids, rows.get("Tags", [])):
            links[str(change[1]["tag_id"])] = change[1]
            changes.append(change)
    value_changes, custom = change_values(workspace, task_id, custom_index.get(str(task_id), {}), data.custom_values,
                                          rows["CustomFields"], bool(values["archived_at"]))
    changes.extend(value_changes)
    result = task_view(workspace, item, tasks, rows["TaskDependencies"], links, custom)
    snapshot = json.dumps(result, ensure_ascii=False)
    if len(snapshot.encode("utf-16-le")) > 100_000:
        raise HubError("payload_too_large", 413, "タスクの内容が保存上限を超えています")
    event = record({"operation_id": str(operation), "actor_id": str(actor.user.id), "source": actor.source,
                    "entity_type": "task", "entity_id": item["id"], "project_id": item["project_id"],
                    "action": action, "request_hash": request_hash,
                    "after": snapshot})
    store.save_rows(workspace, changes, event)
    return result
