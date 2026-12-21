import json
from collections import defaultdict
from typing import Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict

from .google import fingerprint, now, record, unique
from .models import HubError, Principal, Workspace
from .records import Row, WorkspaceRows


class CreateDependency(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prerequisite_id: UUID
    successor_id: UUID


Direction = Literal["incoming", "outgoing", "both"]


def dependency_view(workspace: Workspace, row: Row) -> Row:
    values = {key: row.get(key) for key in ("prerequisite_id", "successor_id", "archived_at")}
    if fingerprint(values) != row.get("content_hash"):
        raise HubError("conflict", 409, "依存関係が直接編集されています")
    digest = fingerprint([str(workspace.id), "TaskDependencies", row["id"], row["version"], row["content_hash"]])
    return {**values, **row, "etag": f'"{digest}"'}


def ensure_acyclic(edges: list[Row], prerequisite: str, successor: str) -> None:
    following: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        if not edge.get("archived_at"):
            following[str(edge["prerequisite_id"])].append(str(edge["successor_id"]))
    pending = [successor]
    visited: set[str] = set()
    while pending:
        task = pending.pop()
        if task == prerequisite:
            raise HubError("conflict", 409, "依存関係が循環しています")
        if task not in visited:
            visited.add(task)
            pending.extend(following[task])


def change_dependency(store: WorkspaceRows, workspace: Workspace, actor: Principal,
                      data: CreateDependency | None, key: str | None,
                      dependency_id: UUID | None, match: str | None) -> Row:
    rows = store.read_rows(workspace, ["TaskDependencies", "Tasks", "ActivityLogs"] if data else ["TaskDependencies"])
    edges = rows["TaskDependencies"]
    if data:
        operation = uuid5(workspace.id, f"{actor.user.id}/task-dependencies/{key}")
        values = data.model_dump(mode="json")
        request_hash = fingerprint(values)
        replay = unique(rows["ActivityLogs"], "operation_id", str(operation))
        if replay:
            if replay["request_hash"] != request_hash:
                raise HubError("conflict", 409, "再送時は元の入力を使用してください")
            return json.loads(str(replay["after"]))
        for task_id in values.values():
            task = unique(rows["Tasks"], "id", task_id)
            if not task or task.get("archived_at"):
                raise HubError("not_found", 404, "タスクが見つかりません")
        for edge in edges:
            dependency_view(workspace, edge)
        ensure_acyclic(edges, values["prerequisite_id"], values["successor_id"])
        pairs = [row for row in edges if all(row[k] == v for k, v in values.items())]
        if len(pairs) > 1 or (pairs and not pairs[0].get("archived_at")):
            raise HubError("conflict", 409, "同じ依存関係が存在します")
        previous = pairs[0] if pairs else None
        values["archived_at"] = None
        item_id = str(previous["id"]) if previous else str(operation)
    else:
        previous = unique(edges, "id", str(dependency_id))
        if not previous or previous.get("archived_at"):
            raise HubError("not_found", 404, "依存関係が見つかりません")
        if not match:
            raise HubError("precondition_required", 428, "If-Match が必要です")
        if dependency_view(workspace, previous)["etag"] != match:
            raise HubError("conflict", 409, "依存関係が更新されています")
        assert dependency_id is not None
        item_id = str(dependency_id)
        operation = uuid5(dependency_id, match)
        request_hash = fingerprint([item_id, match])
        values = {k: previous[k] for k in ("prerequisite_id", "successor_id")}
        values["archived_at"] = now()
    item = record(values, item_id, previous)
    response = dependency_view(workspace, item)
    event = record({"operation_id": str(operation), "actor_id": str(actor.user.id), "source": actor.source,
                    "entity_type": "task_dependency", "entity_id": item_id, "action": "add" if data else "remove",
                    "request_hash": request_hash, "after": json.dumps(response)})
    store.save_rows(workspace, [("TaskDependencies", item, previous)], event)
    return response
