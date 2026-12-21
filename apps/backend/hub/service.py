from __future__ import annotations

import hashlib
import logging
from datetime import UTC, date, datetime
from threading import RLock
from collections.abc import Callable
from typing import Any, Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from zoneinfo import ZoneInfo

from . import assets, entities, folders, integrity, knowledge, recurring, reports
from .assets import DriveFiles
from .imports import ImportedTask, import_batch, parse_csv
from .bulk import BulkPreview, BulkTasks
from .custom_fields import CreateField, FieldType, PatchField, active_values, field_view, value_index, write_field
from .dashboard import Dashboard, summarize
from .dependencies import CreateDependency, Direction, change_dependency, dependency_view
from .google import fingerprint, unique
from .records import Row, WorkspaceRows
from .projects import CreateProject, PatchProject, project_view, write_project
from .tasks import CreateTask, PatchTask, TaskAction, WorkspaceSettings, tag_index, task_settings, task_view, write_task
from .tags import CreateTag, PatchTag, normalized, public, write_tag
from .models import (
    CreateWorkspace, HubError, Membership, Operation, Principal, Resource,
    Role, StorageUnavailable, User, Workspace, WorkspaceSummary,
)


log = logging.getLogger(__name__)


class Registry(Protocol):
    def user_for_uid(self, uid: str) -> User | None: ...
    def memberships(self, user: UUID) -> list[Membership]: ...
    def workspace(self, workspace: UUID) -> Workspace | None: ...
    def operation(self, operation: UUID) -> Operation | None: ...
    def initialization(self, workspace: UUID) -> Operation | None: ...
    def reserve(self, workspace: Workspace, member: Membership, operation: Operation) -> None: ...
    def checkpoint(self, workspace: Workspace, operation: Operation) -> None: ...


class StorageConnection(WorkspaceRows, Protocol):
    def find(self, kind: Resource, workspace: Workspace, operation: UUID) -> str | None: ...
    def create(self, kind: Resource, workspace: Workspace, operation: UUID) -> str: ...
    def initialize(self, workspace: Workspace, operation: UUID) -> None: ...


class Storage(Protocol):
    def connection(self, workspace: UUID) -> StorageConnection | None: ...


class WorkspaceService:
    def __init__(
        self, environment: str, registry: Registry, storage: Storage, creators: frozenset[UUID]
    ) -> None:
        self.environment = environment
        self.registry = registry
        self.storage = storage
        self.creators = creators
        self.lock = RLock()
        self.bulk = BulkTasks()

    def authorize(self, principal: Principal, scope: str = "hub.read") -> None:
        if principal.environment != self.environment or not principal.user.active:
            raise HubError("unauthenticated", 401, "認証してください")
        if principal.source == "mcp" and scope not in principal.scopes:
            raise HubError("forbidden", 403, "操作権限がありません")

    def list(self, principal: Principal) -> list[WorkspaceSummary]:
        self.authorize(principal)
        summaries = []
        for member in self.registry.memberships(principal.user.id):
            if member.active:
                workspace = self.registry.workspace(member.workspace_id)
                if workspace and workspace.enabled:
                    summaries.append(WorkspaceSummary(**workspace.model_dump(), role=member.role))
        return sorted(summaries, key=lambda item: (item.name.casefold(), item.id))

    def member(self, principal: Principal, workspace_id: UUID) -> tuple[Workspace, Role]:
        self.authorize(principal)
        for member in self.registry.memberships(principal.user.id):
            if member.workspace_id == workspace_id and member.active:
                workspace = self.registry.workspace(workspace_id)
                if workspace and workspace.enabled:
                    return workspace, member.role
        raise HubError("not_found", 404, "ワークスペースが見つかりません")

    def get(self, principal: Principal, workspace_id: UUID) -> WorkspaceSummary:
        workspace, role = self.member(principal, workspace_id)
        return WorkspaceSummary(**workspace.model_dump(), role=role)

    def owner(self, principal: Principal, workspace_id: UUID) -> Workspace:
        self.authorize(principal, "hub.admin")
        workspace, role = self.member(principal, workspace_id)
        if role != "owner":
            raise HubError("forbidden", 403, "Owner 権限が必要です")
        return workspace

    def workspace_store(self, actor: Principal, workspace_id: UUID, write: bool) -> tuple[Workspace, WorkspaceRows]:
        workspace, role = self.member(actor, workspace_id)
        if write:
            self.authorize(actor, "hub.write")
            if role == "viewer":
                raise HubError("forbidden", 403, "編集権限が必要です")
        if workspace.provisioning != "ready":
            raise HubError("conflict", 409, "ワークスペースの初期化が必要です")
        store = self.storage.connection(workspace_id)
        if store is None:
            raise StorageUnavailable()
        return workspace, store

    def task_options(self, actor: Principal, workspace_id: UUID) -> dict[str, object]:
        from .tasks import checked_fields

        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            rows = store.read_rows(workspace, ["Tasks", "Tags"])
            return {
                "tasks": [{"id": row["id"], "title": checked_fields(row)["title"]}
                          for row in rows["Tasks"] if not row.get("archived_at")],
                "tags": [public(workspace, row) for row in rows["Tags"] if not row.get("archived_at")],
            }

    def preview_import(self, actor: Principal, workspace_id: UUID, content: str) -> dict[str, ImportedTask]:
        from io import StringIO

        with self.lock:
            self.owner(actor, workspace_id)
            self.workspace_store(actor, workspace_id, True)
        if len(content.encode()) > 4_000_000:
            raise HubError("payload_too_large", 413, "CSVは4MB以内にしてください")
        try:
            return parse_csv(StringIO(content.removeprefix("\ufeff"), newline=""))
        except ValueError as error:
            raise HubError("invalid_input", 422, str(error)) from None

    def import_tasks(self, actor: Principal, workspace_id: UUID, items: dict[str, ImportedTask]) -> dict[str, int]:
        with self.lock:
            self.owner(actor, workspace_id)
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return import_batch(store, workspace, actor, items)

    def report_context(self, actor: Principal, workspace_id: UUID, kind: reports.Kind, start: date) -> reports.Context:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            return reports.context(workspace, store.read_rows(workspace, ["Tasks", "Projects", "TimeEntries"]), kind, start)

    def save_work(self, actor: Principal, workspace_id: UUID, data: reports.SaveReport | reports.LogTime, key: str) -> Row:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return reports.save(store, workspace, actor, data, key)

    def edit_report(self, actor: Principal, workspace_id: UUID, identifier: UUID,
                    data: reports.EditReport, match: str | None) -> Row:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            _, role = self.member(actor, workspace_id)
            return reports.edit_report(store, workspace, actor, role, identifier, data, match)

    def history(self, actor: Principal, workspace_id: UUID, tab: str, cursor: str | None) -> dict[str, object]:
        if tab not in ("Reports", "TimeEntries"):
            raise HubError("invalid_input", 422, "対象を確認してください")
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            items = [reports.checked_record(tab, row) for row in store.read_rows(workspace, [tab])[tab] if not row.get("archived_at")]
            return self.page(items, [self.environment, str(actor.user.id), str(workspace_id), tab], 25, cursor)

    def dashboard(self, actor: Principal, workspace_id: UUID) -> Dashboard:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            rows = store.read_rows(workspace, ["Tasks", "Settings", "Projects"])
            return summarize(rows["Tasks"], task_settings(rows["Settings"]), workspace.timezone, datetime.now(UTC),
                             rows["Projects"])

    def settings(self, actor: Principal, workspace_id: UUID) -> WorkspaceSettings:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            return task_settings(store.read_rows(workspace, ["Settings"])["Settings"])

    def tags(self, actor: Principal, workspace_id: UUID, query: str, archived: bool,
             limit: int, cursor: str | None) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            items = [public(workspace, row) for row in store.read_rows(workspace, ["Tags"])["Tags"]
                     if bool(row.get("archived_at")) == archived and normalized(query) in normalized(str(row["name"]))]
        return self.page(items, [self.environment, str(actor.user.id), str(workspace_id), "Tags", query, archived],
                         limit, cursor)

    @staticmethod
    def page(items: list[dict[str, Any]], context: list[object], limit: int, cursor: str | None) -> dict[str, object]:
        items.sort(key=lambda row: (str(row["created_at"]), str(row["id"])))
        def position(row: dict[str, Any]) -> str:
            return fingerprint([*context, row["created_at"], row["id"]])
        start = 0
        if cursor is not None:
            for index, row in enumerate(items):
                if position(row) == cursor:
                    start = index + 1
                    break
            else:
                raise HubError("invalid_cursor", 400, "カーソルが無効です")
        page = items[start:start + limit]
        return {"data": page, "next_cursor": position(page[-1]) if start + limit < len(items) else None}

    def tag(self, actor: Principal, workspace_id: UUID, tag_id: UUID) -> Row:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            row = unique(store.read_rows(workspace, ["Tags"])["Tags"], "id", str(tag_id))
            if row is None:
                raise HubError("not_found", 404, "タグが見つかりません")
            return public(workspace, row)

    def custom_fields(self, actor: Principal, workspace_id: UUID, kind: FieldType | None, archived: bool,
                      limit: int, cursor: str | None) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            fields = [field_view(workspace, row) for row in store.read_rows(workspace, ["CustomFields"])["CustomFields"]
                      if bool(row.get("archived_at")) == archived and (kind is None or row["type"] == kind)]
        return self.page(fields, [self.environment, str(actor.user.id), str(workspace_id), "CustomFields", kind, archived],
                         limit, cursor)

    def save_field(self, actor: Principal, workspace_id: UUID, data: CreateField | PatchField,
                   key: str | None = None, field_id: UUID | None = None, match: str | None = None) -> dict[str, Any]:
        with self.lock:
            _, role = self.member(actor, workspace_id)
            self.authorize(actor, "hub.admin")
            if role not in ("owner", "admin"):
                raise HubError("forbidden", 403, "管理権限が必要です")
            workspace, store = self.workspace_store(actor, workspace_id, False)
            return write_field(store, workspace, actor, data, key, field_id, match)

    def save_tag(self, actor: Principal, workspace_id: UUID, data: CreateTag | PatchTag,
                 key: str | None = None, tag_id: UUID | None = None, match: str | None = None) -> Row:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return write_tag(store, workspace, actor, data, key, tag_id, match)

    def save_project(self, actor: Principal, workspace_id: UUID, data: CreateProject | PatchProject,
                     key: str | None = None, project_id: UUID | None = None, match: str | None = None) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            result = write_project(store, workspace, actor, data, key, project_id, match)
            if isinstance(data, CreateProject):
                self.prepare_folders(store, workspace, actor, UUID(str(result["result_refs"]["project_id"])))  # type: ignore[index]
            elif "name" in data.model_fields_set and folders.supports(store):
                try:
                    folders.rename(store, workspace, result)  # type: ignore[arg-type]
                except (HubError, StorageUnavailable) as exc:
                    log.warning("project folder rename failed: %s", type(exc).__name__)
            return result

    def prepare_folders(self, store: WorkspaceRows, workspace: Workspace, actor: Principal | None,
                        project_id: UUID) -> bool:
        """Best effort: the project is saved either way, and the scheduler or next Drive use retries."""
        if not folders.supports(store):
            return False
        try:
            folders.project_folders(store, store, workspace, actor, project_id)  # type: ignore[arg-type]
            return True
        except (HubError, StorageUnavailable) as exc:
            log.warning("project folder creation failed: %s", type(exc).__name__)
            return False

    def ensure_project_folders(self, workspace_id: UUID) -> dict[str, int]:
        """Create missing folders for every project in the workspace (scheduler and backfill)."""
        with self.lock:
            workspace = self.registry.workspace(workspace_id)
            if workspace is None or not workspace.enabled or workspace.provisioning != "ready":
                raise HubError("conflict", 409, "ワークスペースの初期化が必要です")
            store = self.storage.connection(workspace_id)
            if store is None:
                raise StorageUnavailable()
            projects = store.read_rows(workspace, ["Projects"])["Projects"]
            missing = [row for row in projects
                       if not row.get("archived_at") and not all(row.get(c) for c in folders.COLUMNS)]
            done = sum(self.prepare_folders(store, workspace, None, UUID(str(row["id"]))) for row in missing)
            return {"projects": len(projects), "missing": len(missing), "created": done}

    def project(self, actor: Principal, workspace_id: UUID, project_id: UUID) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            row = unique(store.read_rows(workspace, ["Projects"])["Projects"], "id", str(project_id))
            if row is None:
                raise HubError("not_found", 404, "プロジェクトが見つかりません")
            return project_view(workspace, row)

    def list_records(self, actor: Principal, workspace_id: UUID, tab: str, q: str, archived: bool,
                     filters: dict[str, str | bool], limit: int, cursor: str | None,
                     tag_ids: tuple[str, ...] = (), due_from: date | None = None,
                     due_to: date | None = None) -> dict[str, object]:
        if due_from and due_to and due_from > due_to:
            raise HubError("validation_error", 422, "期限の開始日は終了日以前にしてください")
        completed = filters.get("completed")
        exact = {k: v for k, v in filters.items() if k != "completed"}
        lower = due_from.isoformat() if due_from else None
        upper = due_to.isoformat() if due_to else None
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            names = ["Tasks", "TaskDependencies", "TaskTags", "CustomValues"] if tab == "Tasks" else ["Projects"]
            rows = store.read_rows(workspace, names)
            custom = value_index(rows.get("CustomValues", []))
            links = tag_index(rows.get("TaskTags", []))
            items = []
            for row in rows[tab]:
                if bool(row.get("archived_at")) != archived:
                    continue
                if tab == "Tasks":
                    item = task_view(workspace, row, rows[tab], rows["TaskDependencies"], links.get(str(row["id"]), {}),
                                     active_values(custom.get(str(row["id"]), {})))
                    if completed is not None and bool(item["completed_at"]) != completed:
                        continue
                    due = item["due_date"]
                    if lower and (not due or due < lower):
                        continue
                    if upper and (not due or due > upper):
                        continue
                    if tag_ids and not set(tag_ids).issubset(item["tag_ids"]):
                        continue
                    search = f"{item['title']} {item['description']}"
                else:
                    item = project_view(workspace, row)
                    search = f"{item['name']} {item['summary']}"
                if normalized(q) in normalized(search) and all(item[k] == v for k, v in exact.items()):
                    items.append(item)
        context: list[object] = [self.environment, str(actor.user.id), str(workspace_id), tab, q, archived, filters, tag_ids]
        if lower or upper:
            context.extend([lower, upper])
        return self.page(items, context, limit, cursor)

    def dependencies(self, actor: Principal, workspace_id: UUID, task_id: UUID | None, direction: Direction,
                     limit: int, cursor: str | None) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            rows = store.read_rows(workspace, ["TaskDependencies"])
            items = []
            for row in rows["TaskDependencies"]:
                if row.get("archived_at"):
                    continue
                incoming = direction != "outgoing" and row["successor_id"] == str(task_id)
                outgoing = direction != "incoming" and row["prerequisite_id"] == str(task_id)
                if task_id is None or incoming or outgoing:
                    items.append(dependency_view(workspace, row))
        return self.page(items, [self.environment, str(actor.user.id), str(workspace_id), "TaskDependencies",
                                 str(task_id), direction], limit, cursor)

    def save_dependency(self, actor: Principal, workspace_id: UUID, data: CreateDependency | None,
                        key: str | None = None, dependency_id: UUID | None = None, match: str | None = None) -> Row:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return change_dependency(store, workspace, actor, data, key, dependency_id, match)

    def preview_tasks(self, actor: Principal, workspace_id: UUID, data: BulkPreview, key: str) -> dict[str, Any]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return self.bulk.preview(store, workspace, actor, data, key)

    def commit_tasks(self, actor: Principal, workspace_id: UUID, token: str, key: str) -> dict[str, Any]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return self.bulk.commit(store, workspace, actor, token, key)

    def save_task(self, actor: Principal, workspace_id: UUID, data: CreateTask | PatchTask | TaskAction,
                  key: str | None = None, task_id: UUID | None = None, match: str | None = None) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return write_task(store, workspace, actor, data, key, task_id, match)

    def task(self, actor: Principal, workspace_id: UUID, task_id: UUID) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            rows = store.read_rows(workspace, ["Tasks", "TaskDependencies", "TaskTags", "CustomValues"])
            item = unique(rows["Tasks"], "id", str(task_id))
            if item is None:
                raise HubError("not_found", 404, "タスクが見つかりません")
            return task_view(workspace, item, rows["Tasks"], rows["TaskDependencies"],
                             tag_index(rows["TaskTags"]).get(str(task_id), {}),
                             active_values(value_index(rows["CustomValues"]).get(str(task_id), {})))

    def create(self, principal: Principal, data: CreateWorkspace, key: str) -> Operation:
        self.authorize(principal, "hub.admin")
        if principal.user.id not in self.creators:
            raise HubError("forbidden", 403, "ワークスペース作成権限がありません")
        namespace = f"ai-project-hub/{self.environment}/{principal.user.id}/"
        operation_id = uuid5(NAMESPACE_URL, namespace + "operation/" + key)
        fingerprint = hashlib.sha256(data.model_dump_json().encode()).hexdigest()
        with self.lock:
            existing = self.registry.operation(operation_id)
            if existing:
                if existing.request_hash != fingerprint:
                    raise HubError("conflict", 409, "再送時は元の入力を使用してください")
                return existing
            workspace = Workspace(id=uuid5(NAMESPACE_URL, namespace + "workspace/" + key), **data.model_dump())
            member = Membership(workspace_id=workspace.id, user_id=principal.user.id, role="owner")
            operation = Operation(
                id=operation_id, workspace_id=workspace.id, actor_id=principal.user.id,
                request_hash=fingerprint,
            )
            self.registry.reserve(workspace, member, operation)
            return operation

    def operation(self, principal: Principal, workspace_id: UUID, operation_id: UUID) -> Operation:
        _, role = self.member(principal, workspace_id)
        operation = self.registry.operation(operation_id)
        if (
            operation is None or operation.workspace_id != workspace_id
            or (operation.actor_id != principal.user.id and role not in {"owner", "admin"})
        ):
            raise HubError("not_found", 404, "操作が見つかりません")
        return operation

    def initialization(self, principal: Principal, workspace_id: UUID) -> Operation:
        self.owner(principal, workspace_id)
        operation = self.registry.initialization(workspace_id)
        if operation is None:
            raise HubError("not_found", 404, "初期化操作が見つかりません")
        return operation

    def resume(self, principal: Principal, workspace_id: UUID, operation_id: UUID) -> Operation:
        with self.lock:
            workspace = self.owner(principal, workspace_id)
            operation = self.operation(principal, workspace_id, operation_id)
            if operation.state == "ready":
                return operation
            try:
                connection = self.storage.connection(workspace_id)
                if connection is None:
                    return operation
                for kind in ("drive_folder_id", "management_sheet_id"):
                    self._ensure_resource(connection, kind, workspace, operation)
                connection.initialize(workspace, operation.id)
            except StorageUnavailable:
                workspace.provisioning = operation.state = "needs_repair"
                operation.errors = ["storage_unconfirmed"]
            else:
                workspace.provisioning = operation.state = "ready"
                operation.progress = "ready"
                operation.errors = []
            self.registry.checkpoint(workspace, operation)
            return operation

    def _ensure_resource(
        self, connection: StorageConnection, kind: Resource, workspace: Workspace, operation: Operation
    ) -> None:
        if kind in operation.result_refs:
            return
        resource_id = connection.find(kind, workspace, operation.id)
        if resource_id is None:
            if operation.attempted == kind:
                raise StorageUnavailable()
            operation.attempted = kind
            operation.progress = kind
            self.registry.checkpoint(workspace, operation)
            resource_id = connection.create(kind, workspace, operation.id)
        setattr(workspace, kind, resource_id)
        operation.result_refs[kind] = resource_id
        operation.attempted = None
        self.registry.checkpoint(workspace, operation)

    # Phase 5-7 -------------------------------------------------------------
    def admin_store(self, actor: Principal, workspace_id: UUID) -> tuple[Workspace, WorkspaceRows]:
        _, role = self.member(actor, workspace_id)
        self.authorize(actor, "hub.admin")
        if role not in ("owner", "admin"):
            raise HubError("forbidden", 403, "管理権限が必要です")
        return self.workspace_store(actor, workspace_id, False)

    @staticmethod
    def drive(store: WorkspaceRows) -> DriveFiles:
        if not all(hasattr(store, name) for name in ("file_info", "read_file", "create_file", "update_file")):
            raise StorageUnavailable()
        return store  # type: ignore[return-value]

    def read(self, actor: Principal, workspace_id: UUID, names: list[str]) -> tuple[Workspace, dict[str, list[Row]]]:
        workspace, store = self.workspace_store(actor, workspace_id, False)
        return workspace, store.read_rows(workspace, names)

    def instructions(self, actor: Principal, workspace_id: UUID, project_id: UUID) -> dict[str, object]:
        project = self.project(actor, workspace_id, project_id)
        return {"project_id": project["id"], "instructions": project["instructions"], "etag": project["etag"]}

    def save_instructions(self, actor: Principal, workspace_id: UUID, project_id: UUID,
                          data: knowledge.EditInstructions, match: str | None) -> dict[str, object]:
        project = self.save_project(actor, workspace_id, PatchProject(instructions=data.instructions),
                                    project_id=project_id, match=match)
        return {"project_id": project["id"], "instructions": project["instructions"], "etag": project["etag"]}

    def decisions(self, actor: Principal, workspace_id: UUID, project_id: UUID, status: str | None,
                  limit: int, cursor: str | None) -> dict[str, object]:
        with self.lock:
            workspace, rows = self.read(actor, workspace_id, ["Projects", "Decisions"])
            entities.active_project(rows, project_id)
            items = [item for item in knowledge.project_records(workspace, knowledge.DECISIONS, rows["Decisions"],
                                                                project_id, None)
                     if status is None or item["status"] == status]
        return self.page(items, [self.environment, str(actor.user.id), str(workspace_id), "Decisions",
                                 str(project_id), status], limit, cursor)

    def save_decision(self, actor: Principal, workspace_id: UUID, data: knowledge.CreateDecision,
                      key: str) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return knowledge.save_decision(store, workspace, actor, data, key)

    def change_decision(self, actor: Principal, workspace_id: UUID, identifier: UUID,
                        data: knowledge.PatchDecision, match: str | None) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return knowledge.change_decision(store, workspace, actor, identifier, data, match)

    def handoffs(self, actor: Principal, workspace_id: UUID, project_id: UUID, limit: int,
                 cursor: str | None) -> dict[str, object]:
        with self.lock:
            workspace, rows = self.read(actor, workspace_id, ["Projects", "Handoffs"])
            entities.active_project(rows, project_id)
            items = knowledge.project_records(workspace, knowledge.HANDOFFS, rows["Handoffs"], project_id, None)
        items.sort(key=lambda row: (str(row["created_at"]), str(row["id"])), reverse=True)
        return self.newest_page(items, [self.environment, str(actor.user.id), str(workspace_id), "Handoffs",
                                        str(project_id)], limit, cursor)

    def latest_handoff(self, actor: Principal, workspace_id: UUID, project_id: UUID) -> dict[str, object] | None:
        page = self.handoffs(actor, workspace_id, project_id, 1, None)["data"]
        return page[0] if page else None  # type: ignore[index]

    def save_handoff(self, actor: Principal, workspace_id: UUID, data: knowledge.CreateHandoff,
                     key: str) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return knowledge.save_handoff(store, workspace, actor, data, key)

    def links(self, actor: Principal, workspace_id: UUID, project_id: UUID, archived: bool, limit: int,
              cursor: str | None) -> dict[str, object]:
        with self.lock:
            workspace, rows = self.read(actor, workspace_id, ["Projects", "ExternalLinks"])
            entities.active_project(rows, project_id)
            items = knowledge.project_records(workspace, knowledge.LINKS, rows["ExternalLinks"], project_id, archived)
        return self.page(items, [self.environment, str(actor.user.id), str(workspace_id), "ExternalLinks",
                                 str(project_id), archived], limit, cursor)

    def save_link(self, actor: Principal, workspace_id: UUID, data: knowledge.CreateLink | knowledge.PatchLink,
                  key: str | None = None, identifier: UUID | None = None, match: str | None = None) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return knowledge.save_link(store, workspace, actor, data, key, identifier, match)

    def activity(self, actor: Principal, workspace_id: UUID, since: datetime | None, project_id: UUID | None,
                 entity_type: str | None, action: str | None, limit: int, cursor: str | None) -> dict[str, object]:
        with self.lock:
            _, role = self.member(actor, workspace_id)
            detailed = role in ("owner", "admin") and (actor.source == "rest" or "hub.admin" in actor.scopes)
            _, rows = self.read(actor, workspace_id, ["ActivityLogs"])
            items = knowledge.activity(rows["ActivityLogs"], since, project_id, entity_type, action, detailed)
        return self.page(items, [self.environment, str(actor.user.id), str(workspace_id), "ActivityLogs",
                                 since.isoformat() if since else None, str(project_id), entity_type, action],
                         limit, cursor)

    def project_context(self, actor: Principal, workspace_id: UUID, project_id: UUID, level: knowledge.Level,
                        limit: int, max_chars: int) -> dict[str, object]:
        names = ["Projects", "Tasks", "Handoffs"]
        if level != "minimal":
            names += ["Decisions", "Assets"]
        if level == "detailed":
            names += ["ExternalLinks", "ActivityLogs"]
        with self.lock:
            workspace, rows = self.read(actor, workspace_id, names)
            return knowledge.project_context(workspace, rows, project_id, level, limit, max_chars)

    def assets(self, actor: Principal, workspace_id: UUID, project_id: UUID | None, query: str,
               availability: assets.Availability | None, archived: bool, limit: int,
               cursor: str | None) -> dict[str, object]:
        with self.lock:
            workspace, rows = self.read(actor, workspace_id, ["Assets"])
            items = assets.list_assets(workspace, rows["Assets"], project_id, query, availability, archived)
        return self.page(items, [self.environment, str(actor.user.id), str(workspace_id), "Assets",
                                 str(project_id), query, availability, archived], limit, cursor)

    def asset(self, actor: Principal, workspace_id: UUID, identifier: UUID) -> dict[str, object]:
        with self.lock:
            workspace, rows = self.read(actor, workspace_id, ["Assets"])
            row = entities.find(rows["Assets"], identifier)
            if row is None:
                raise HubError("not_found", 404, "資料が見つかりません")
            return entities.view(workspace, assets.ASSETS, row)

    def save_asset(self, actor: Principal, workspace_id: UUID, data: assets.RegisterAsset | assets.CreateAsset,
                   key: str) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return assets.register(store, self.drive(store), workspace, actor, data, key)

    def change_asset(self, actor: Principal, workspace_id: UUID, identifier: UUID, data: assets.PatchAsset,
                     match: str | None) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return assets.change(store, self.drive(store), workspace, actor, identifier, data, match)

    def asset_content(self, actor: Principal, workspace_id: UUID, identifier: UUID, offset: int,
                      limit: int) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, False)
            return assets.read(store, self.drive(store), workspace, identifier, offset, limit)

    def project_projection(self, actor: Principal, workspace_id: UUID, project_id: UUID) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return assets.project_projection(store, self.drive(store), workspace, actor, project_id)

    def recurring(self, actor: Principal, workspace_id: UUID, enabled: bool | None, limit: int,
                  cursor: str | None) -> dict[str, object]:
        with self.lock:
            workspace, rows = self.read(actor, workspace_id, ["RecurringTasks"])
            items = [entities.view(workspace, recurring.RECURRING, row) for row in rows["RecurringTasks"]]
            items = [item for item in items if enabled is None or item["enabled"] == enabled]
        return self.page(items, [self.environment, str(actor.user.id), str(workspace_id), "RecurringTasks", enabled],
                         limit, cursor)

    def recurring_rule(self, actor: Principal, workspace_id: UUID, identifier: UUID) -> dict[str, object]:
        with self.lock:
            workspace, rows = self.read(actor, workspace_id, ["RecurringTasks"])
            row = entities.find(rows["RecurringTasks"], identifier)
            if row is None:
                raise HubError("not_found", 404, "繰り返し設定が見つかりません")
            return entities.view(workspace, recurring.RECURRING, row)

    def save_recurring(self, actor: Principal, workspace_id: UUID,
                       data: recurring.CreateRecurring | recurring.PatchRecurring, key: str | None = None,
                       identifier: UUID | None = None, match: str | None = None) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return recurring.save_rule(store, workspace, actor, data, key, identifier, match)

    def generate_recurring(self, actor: Principal, workspace_id: UUID, target: date | None,
                           key: str) -> dict[str, object]:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            day = target or datetime.now(UTC).astimezone(ZoneInfo(workspace.timezone)).date()
            return recurring.generate(store, workspace, actor, day, f"manual/{actor.user.id}/{key}")

    def time_entries(self, actor: Principal, workspace_id: UUID, start: date | None, end: date | None,
                     project_id: UUID | None, task_id: UUID | None, user_id: UUID | None, limit: int,
                     cursor: str | None) -> dict[str, object]:
        with self.lock:
            workspace, rows = self.read(actor, workspace_id, ["Tasks", "TimeEntries"])
            items = recurring.time_entries(workspace, rows, start, end, project_id, task_id, user_id)
        return self.page(items, [self.environment, str(actor.user.id), str(workspace_id), "TimeEntries",
                                 str(start), str(end), str(project_id), str(task_id), str(user_id)], limit, cursor)

    def time_summary(self, actor: Principal, workspace_id: UUID, start: date, end: date, group_by: recurring.GroupBy,
                     project_id: UUID | None, task_id: UUID | None) -> dict[str, object]:
        with self.lock:
            workspace, rows = self.read(actor, workspace_id, ["Tasks", "Projects", "TimeEntries"])
            return recurring.summary(workspace, rows, start, end, group_by, project_id, task_id)

    def edit_time(self, actor: Principal, workspace_id: UUID, identifier: UUID, data: recurring.PatchTime,
                  match: str | None) -> Row:
        with self.lock:
            workspace, store = self.workspace_store(actor, workspace_id, True)
            _, role = self.member(actor, workspace_id)
            return recurring.edit_time(store, workspace, actor, role, identifier, data, match)

    def reports_filtered(self, actor: Principal, workspace_id: UUID, kind: str | None, start: date | None,
                         end: date | None, limit: int, cursor: str | None) -> dict[str, object]:
        with self.lock:
            _, rows = self.read(actor, workspace_id, ["Reports"])
            items = recurring.report_filter(rows["Reports"], kind, start, end)
        return self.page(items, [self.environment, str(actor.user.id), str(workspace_id), "Reports.v2",
                                 kind, str(start), str(end)], limit, cursor)

    def report(self, actor: Principal, workspace_id: UUID, identifier: UUID) -> dict[str, object]:
        with self.lock:
            _, rows = self.read(actor, workspace_id, ["Reports"])
            items = [item for item in recurring.report_filter(rows["Reports"], None, None, None)
                     if item["id"] == str(identifier)]
        if not items:
            raise HubError("not_found", 404, "報告が見つかりません")
        return items[0]

    def reconcile(self, actor: Principal, workspace_id: UUID, dry_run: bool, key: str) -> dict[str, object]:
        with self.lock:
            workspace, store = self.admin_store(actor, workspace_id)
            return integrity.reconcile(store, workspace, actor, dry_run, f"manual/{actor.user.id}/{key}")

    def conflicts(self, actor: Principal, workspace_id: UUID, status: str | None, entity_type: str | None,
                  limit: int, cursor: str | None) -> dict[str, object]:
        with self.lock:
            workspace, store = self.admin_store(actor, workspace_id)
            rows = store.read_rows(workspace, ["SyncConflicts"])
            items = integrity.list_conflicts(workspace, rows["SyncConflicts"], status, entity_type)
        items.sort(key=lambda row: (str(row["created_at"]), str(row["id"])), reverse=True)
        return self.newest_page(items, [self.environment, str(actor.user.id), str(workspace_id), "SyncConflicts",
                                        status, entity_type], limit, cursor)

    def conflict(self, actor: Principal, workspace_id: UUID, identifier: UUID) -> dict[str, object]:
        with self.lock:
            workspace, store = self.admin_store(actor, workspace_id)
            from .schema import WORKSPACE_TABS
            rows = store.read_rows(workspace, list(WORKSPACE_TABS))
            row = entities.find(rows["SyncConflicts"], identifier)
            if row is None:
                raise HubError("not_found", 404, "競合が見つかりません")
            return integrity.with_current_hash(integrity.conflict_view(workspace, row), rows)

    def resolve_conflict(self, actor: Principal, workspace_id: UUID, identifier: UUID,
                         data: integrity.Resolve) -> dict[str, object]:
        with self.lock:
            workspace, store = self.admin_store(actor, workspace_id)
            return integrity.resolve(store, workspace, actor, identifier, data)

    def run_job(self, workspace_id: UUID, kind: str, run_id: str, target: date | None) -> dict[str, object]:
        """Signed scheduler entry point. Membership does not apply; the signature binds the workspace."""
        with self.lock:
            workspace = self.registry.workspace(workspace_id)
            if workspace is None or not workspace.enabled:
                raise HubError("not_found", 404, "ワークスペースが見つかりません")
            if workspace.provisioning != "ready":
                raise HubError("conflict", 409, "ワークスペースの初期化が必要です")
            store = self.storage.connection(workspace_id)
            if store is None:
                raise StorageUnavailable()
            if kind == "recurrence":
                day = target or datetime.now(UTC).astimezone(ZoneInfo(workspace.timezone)).date()
                return recurring.generate(store, workspace, None, day, f"job/{run_id}")
            if kind == "reconcile":
                return integrity.reconcile(store, workspace, None, False, f"job/{run_id}")
            raise HubError("invalid_input", 400, "未対応のジョブです")

    def newest_page(self, items: list[dict[str, Any]], context: list[object], limit: int,
                    cursor: str | None) -> dict[str, object]:
        """Like page() but keeps the caller's newest-first order."""
        def position(row: dict[str, Any]) -> str:
            return fingerprint([*context, row["created_at"], row["id"]])
        start = 0
        if cursor is not None:
            for index, row in enumerate(items):
                if position(row) == cursor:
                    start = index + 1
                    break
            else:
                raise HubError("invalid_cursor", 400, "カーソルが無効です")
        page = items[start:start + limit]
        return {"data": page, "next_cursor": position(page[-1]) if start + limit < len(items) else None}

    def scheduled_run(self, today: Callable[[Workspace], date] | None = None) -> dict[str, object]:
        """Generate today's recurring tasks for every ready workspace of the configured owners."""
        results: dict[str, object] = {}
        seen: set[UUID] = set()
        for owner in sorted(self.creators):
            for member in self.registry.memberships(owner):
                if not member.active or member.workspace_id in seen:
                    continue
                seen.add(member.workspace_id)
                workspace = self.registry.workspace(member.workspace_id)
                if workspace is None or not workspace.enabled or workspace.provisioning != "ready":
                    continue
                day = today(workspace) if today else datetime.now(UTC).astimezone(ZoneInfo(workspace.timezone)).date()
                try:
                    result = self.run_job(workspace.id, "recurrence", f"local/{day.isoformat()}", day)
                    results[str(workspace.id)] = len(result["created_task_ids"])  # type: ignore[arg-type]
                    self.ensure_project_folders(workspace.id)
                except (HubError, StorageUnavailable) as exc:
                    results[str(workspace.id)] = getattr(exc, "code", "retry_later")
        return results

    def migrate_sheet(self, actor: Principal, workspace_id: UUID, rows: list[list[str]],
                      dry_run: bool) -> dict[str, object]:
        """Owner-only migration of the 9-column task sheet. Safe to rerun."""
        from . import migration

        with self.lock:
            self.owner(actor, workspace_id)
            workspace, store = self.workspace_store(actor, workspace_id, True)
            return migration.migrate(store, workspace, actor, rows, dry_run)
