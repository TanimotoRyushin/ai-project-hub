"""Shared create/update/view helpers for simple workspace records."""
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid5

from .google import fingerprint, record, unique
from .models import HubError, Principal, Workspace
from .records import Row, RowChange, WorkspaceRows
from .schema import WORKSPACE_TABS

# Columns whose empty cell is read back as "" (Sheets drops empty strings).
TEXT_DEFAULTS: dict[str, tuple[str, ...]] = {
    "Projects": ("summary", "background", "purpose", "instructions"),
    "Tasks": ("description",),
    "TimeEntries": ("description",),
    "Decisions": ("impact",),
}


@dataclass(frozen=True)
class Spec:
    tab: str
    entity: str
    label: str
    json_fields: tuple[str, ...] = ()
    text_fields: tuple[str, ...] = field(default=())


def columns(tab: str) -> tuple[str, ...]:
    return WORKSPACE_TABS[tab][5:]


def stored_fields(tab: str, row: Row) -> Row:
    values = {key: row.get(key) for key in columns(tab)}
    for key in TEXT_DEFAULTS.get(tab, ()):
        if values[key] is None:
            values[key] = ""
    return values


def is_intact(tab: str, row: Row) -> bool:
    return fingerprint(stored_fields(tab, row)) == row.get("content_hash")


def etag(workspace: Workspace, tab: str, row: Row) -> str:
    return '"' + fingerprint([str(workspace.id), tab, row["id"], row["version"], row["content_hash"]]) + '"'


def view(workspace: Workspace, spec: Spec, row: Row) -> dict[str, Any]:
    values = stored_fields(spec.tab, row)
    if fingerprint(values) != row.get("content_hash"):
        raise HubError("conflict", 409, f"{spec.label}が直接編集されています")
    result: dict[str, Any] = {**row, **values}
    for key in spec.json_fields:
        raw = values.get(key)
        try:
            result[key] = json.loads(str(raw)) if raw not in (None, "") else None
        except ValueError:
            raise HubError("conflict", 409, f"{spec.label}が直接編集されています") from None
    result["etag"] = etag(workspace, spec.tab, row)
    return result


def encode(spec: Spec, values: dict[str, Any]) -> Row:
    result: Row = {}
    for key, value in values.items():
        if key in spec.json_fields and value is not None:
            result[key] = json.dumps(value, ensure_ascii=False)
        else:
            result[key] = value
    return result


def find(rows: Iterable[Row], identifier: UUID | str) -> Row | None:
    return unique(list(rows), "id", str(identifier))


def active_project(rows: dict[str, list[Row]], project_id: UUID | str) -> Row:
    project = find(rows["Projects"], project_id)
    if project is None or project.get("archived_at"):
        raise HubError("not_found", 404, "プロジェクトが見つかりません")
    return project


def event(operation: UUID | str, actor: Principal | None, entity: str, entity_id: str, action: str,
          request_hash: str, project_id: str | None = None, after: object = None, before: object = None,
          source: str | None = None) -> Row:
    return record({
        "operation_id": str(operation), "actor_id": str(actor.user.id) if actor else None,
        "source": source or (actor.source if actor else "job"), "entity_type": entity, "entity_id": entity_id,
        "project_id": project_id, "action": action,
        "before": json.dumps(before, ensure_ascii=False) if before is not None else None,
        "after": json.dumps(after, ensure_ascii=False) if after is not None else None,
        "request_hash": request_hash, "result_refs": None,
    })


def replay(rows: dict[str, list[Row]], operation: UUID, request_hash: str) -> dict[str, Any] | None:
    previous = unique(rows["ActivityLogs"], "operation_id", str(operation))
    if previous is None:
        return None
    if previous["request_hash"] != request_hash:
        raise HubError("conflict", 409, "再送時は元の入力を使用してください")
    return json.loads(str(previous["after"]))


def create(store: WorkspaceRows, workspace: Workspace, actor: Principal, spec: Spec, values: dict[str, Any],
           key: str, request: dict[str, Any], extra: list[RowChange] | None = None,
           rows: dict[str, list[Row]] | None = None, project_id: str | None = None) -> dict[str, Any]:
    """Append a record and its activity log in one batch. Retries with the same key return the first result."""
    if rows is None:
        rows = store.read_rows(workspace, ["ActivityLogs"])
    operation = operation_id(workspace, actor, spec.tab, key)
    request_hash = fingerprint(request)
    previous = replay(rows, operation, request_hash)
    if previous is not None:
        return previous
    item = record(encode(spec, values), str(operation))
    result = view(workspace, spec, item)
    store.save_rows(workspace, [(spec.tab, item, None), *(extra or [])],
                    event(operation, actor, spec.entity, item["id"], "create", request_hash, project_id, result))
    return result


def operation_id(workspace: Workspace, actor: Principal, tab: str, key: str) -> UUID:
    if not key:
        raise HubError("precondition_required", 428, "Idempotency-Key が必要です")
    return uuid5(workspace.id, f"{actor.user.id}/{tab}/{key}")


def checked_previous(workspace: Workspace, spec: Spec, rows: list[Row], identifier: UUID, match: str | None) -> Row:
    previous = find(rows, identifier)
    if previous is None:
        raise HubError("not_found", 404, f"{spec.label}が見つかりません")
    if not match:
        raise HubError("precondition_required", 428, "If-Match が必要です")
    if view(workspace, spec, previous)["etag"] != match:
        raise HubError("conflict", 409, f"{spec.label}が更新されています")
    return previous


def update(store: WorkspaceRows, workspace: Workspace, actor: Principal, spec: Spec, previous: Row,
           changes: dict[str, Any], match: str, extra: list[RowChange] | None = None,
           project_id: str | None = None) -> dict[str, Any]:
    values = stored_fields(spec.tab, previous) | encode(spec, changes)
    item = record(values, str(previous["id"]), previous)
    result = view(workspace, spec, item)
    before = view(workspace, spec, previous)
    request_hash = fingerprint(encode(spec, changes))
    store.save_rows(workspace, [(spec.tab, item, previous), *(extra or [])],
                    event(uuid5(UUID(str(previous["id"])), match), actor, spec.entity, item["id"], "update",
                          request_hash, project_id, result, before))
    return result
