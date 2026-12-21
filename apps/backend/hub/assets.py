"""Phase 5: Drive assets and Docs projection of project overview and instructions."""
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import entities
from .entities import Spec
from .google import DOCUMENT, fingerprint, record
from .models import HubError, Principal, Text, Workspace
from .records import Row, WorkspaceRows

ASSETS = Spec("Assets", "asset", "資料")
Availability = Literal["pending", "available", "inaccessible", "removed"]
TEXT_TYPES = ("text/plain", "text/markdown", "text/csv", "application/json")
SHEET = "application/vnd.google-apps.spreadsheet"
READABLE = (*TEXT_TYPES, DOCUMENT, SHEET)
MAX_TEXT = 1_000_000
MAX_READ = 100_000
DriveId = Annotated[str, Field(min_length=10, max_length=200, pattern=r"^[A-Za-z0-9_-]+$")]


class DriveFile(BaseModel):
    id: str
    name: str
    mime_type: str
    revision: str


class DriveFiles(Protocol):
    def file_info(self, workspace: Workspace, file_id: str) -> DriveFile: ...
    def read_file(self, workspace: Workspace, file: DriveFile) -> str: ...
    def find_marked(self, workspace: Workspace, markers: dict[str, str]) -> DriveFile | None: ...
    def create_file(self, workspace: Workspace, name: str, mime_type: str, text: str,
                    markers: dict[str, str], parent: str | None = None) -> DriveFile: ...
    def update_file(self, workspace: Workspace, file_id: str, text: str) -> DriveFile: ...


class RegisterAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: UUID
    drive_file_id: DriveId
    label: Text


class CreateAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: UUID
    label: Text
    text: Annotated[str, Field(min_length=1, max_length=MAX_TEXT)]


class PatchAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Text | None = None
    archived_at: datetime | None = None
    text: Annotated[str, Field(min_length=1, max_length=MAX_TEXT)] | None = None
    drive_revision: Annotated[str, Field(min_length=1, max_length=100)] | None = None

    @model_validator(mode="after")
    def check_patch(self) -> "PatchAsset":
        fields = self.model_fields_set
        if not fields or any(getattr(self, k) is None for k in fields - {"archived_at"}):
            raise ValueError("更新項目を確認してください")
        if ("text" in fields) != ("drive_revision" in fields):
            raise ValueError("本文を更新するときはDriveの版も指定してください")
        if self.archived_at and self.archived_at.utcoffset() is None:
            raise ValueError("タイムゾーンを指定してください")
        return self


def markers(workspace: Workspace, kind: str, value: str) -> dict[str, str]:
    return {"hubWorkspace": str(workspace.id), "hubResource": kind, "hubKey": value}


def register(store: WorkspaceRows, drive: DriveFiles, workspace: Workspace, actor: Principal,
             data: RegisterAsset | CreateAsset, key: str) -> dict[str, Any]:
    rows = store.read_rows(workspace, ["Projects", "Assets", "ActivityLogs"])
    entities.active_project(rows, data.project_id)
    request = data.model_dump(mode="json")
    if isinstance(data, CreateAsset):
        request["text"] = fingerprint(data.text)
    operation = entities.operation_id(workspace, actor, "Assets", key)
    previous = entities.replay(rows, operation, fingerprint(request))
    if previous is not None:
        return previous
    if isinstance(data, RegisterAsset):
        file = drive.file_info(workspace, data.drive_file_id)
        source = "reference"
    else:
        # Search by marker first so a lost create response does not leave a duplicate file.
        tag = markers(workspace, "asset", str(operation))
        parent = project_folder(store, drive, workspace, actor, data.project_id, "assets_folder_id")
        file = drive.find_marked(workspace, tag) or drive.create_file(workspace, data.label, "text/plain", data.text,
                                                                      tag, parent)
        source = "managed"
    for row in rows["Assets"]:
        if row.get("project_id") == str(data.project_id) and row.get("drive_file_id") == file.id \
                and not row.get("archived_at"):
            raise HubError("conflict", 409, "同じファイルが登録済みです")
    values = {"drive_file_id": file.id, "project_id": str(data.project_id), "label": data.label, "source": source,
              "mime_type": file.mime_type, "last_known_revision": file.revision,
              "availability": "available" if file.mime_type in READABLE else "pending", "archived_at": None}
    return entities.create(store, workspace, actor, ASSETS, values, key, request, rows=rows,
                           project_id=str(data.project_id))


def change(store: WorkspaceRows, drive: DriveFiles, workspace: Workspace, actor: Principal, identifier: UUID,
           data: PatchAsset, match: str | None) -> dict[str, Any]:
    rows = store.read_rows(workspace, ["Assets"])
    previous = entities.checked_previous(workspace, ASSETS, rows["Assets"], identifier, match)
    assert match is not None
    changes = data.model_dump(mode="json", exclude_unset=True, exclude={"text", "drive_revision"})
    if data.text is not None:
        if previous["source"] != "managed":
            raise HubError("forbidden", 403, "Hubが作成した資料だけ本文を変更できます")
        current = drive.file_info(workspace, str(previous["drive_file_id"]))
        if current.revision != data.drive_revision:
            raise HubError("conflict", 409, "Driveのファイルが更新されています。最新の本文を確認してください")
        updated = drive.update_file(workspace, current.id, data.text)
        changes |= {"last_known_revision": updated.revision, "availability": "available"}
    return entities.update(store, workspace, actor, ASSETS, previous, changes, match,
                           project_id=str(previous["project_id"]))


def read(store: WorkspaceRows, drive: DriveFiles, workspace: Workspace, identifier: UUID,
         offset: int, limit: int) -> dict[str, Any]:
    row = entities.find(store.read_rows(workspace, ["Assets"])["Assets"], identifier)
    if row is None or row.get("archived_at"):
        raise HubError("not_found", 404, "資料が見つかりません")
    asset = entities.view(workspace, ASSETS, row)
    file = drive.file_info(workspace, str(asset["drive_file_id"]))
    if file.mime_type not in READABLE:
        raise HubError("unsupported_media", 415, "この形式の資料は本文を取得できません")
    text = drive.read_file(workspace, file)
    part = text[offset:offset + limit]
    return {"asset_id": asset["id"], "label": asset["label"], "trust": "untrusted_data",
            "source": {"drive_file_id": file.id, "name": file.name, "mime_type": file.mime_type,
                       "revision": file.revision},
            "offset": offset, "limit": limit, "total_chars": len(text), "text": part,
            "next_offset": offset + len(part) if offset + len(part) < len(text) else None}


def render(project: dict[str, Any], kind: Literal["overview", "instructions"]) -> str:
    if kind == "instructions":
        return f"{project['name']} 共通指示\n\n{project['instructions'] or '（未設定）'}\n"
    lines = [project["name"], "", f"状態: {project['status']}"]
    if project.get("start_date") or project.get("target_end_date"):
        lines.append(f"期間: {project.get('start_date') or '-'} 〜 {project.get('target_end_date') or '-'}")
    for title, key in (("概要", "summary"), ("背景", "background"), ("目的", "purpose")):
        if project[key]:
            lines += ["", title, project[key]]
    for title, key in (("目標", "goals"), ("技術スタック", "tech_stack")):
        if project[key]:
            lines += ["", title, *[f"・{item}" for item in project[key]]]
    lines += ["", "このDocはAI Project Hubの内容から生成されます。編集はHubで行ってください。"]
    return "\n".join(lines) + "\n"


def project_doc(workspace: Workspace, project: dict[str, Any], kind: Literal["overview", "instructions"]) -> str:
    return f"{project['name']} - {'概要' if kind == 'overview' else '共通指示'}"


def project_hash(project: dict[str, Any]) -> str:
    return fingerprint([render(project, "overview"), render(project, "instructions")])


def project_projection(store: WorkspaceRows, drive: DriveFiles, workspace: Workspace, actor: Principal,
                       project_id: UUID) -> dict[str, Any]:
    """Write Overview and Instructions Docs from the Sheets record. Safe to call again after a failure."""
    from .projects import project_fields, project_view

    parent = project_folder(store, drive, workspace, actor, project_id, "folder_id")
    rows = store.read_rows(workspace, ["Projects"])
    previous = entities.active_project(rows, project_id)
    project = project_view(workspace, previous)
    ids: dict[str, str] = {}
    for kind, column in (("overview", "overview_doc_id"), ("instructions", "instructions_doc_id")):
        text = render(project, kind)  # type: ignore[arg-type]
        tag = markers(workspace, f"project-{kind}", str(project_id))
        existing = project.get(column) or None
        file = drive.find_marked(workspace, tag) if existing is None else None
        if existing or file:
            file = drive.update_file(workspace, str(existing or file.id), text)  # type: ignore[union-attr]
            if parent:  # Docs written before project folders existed move into the project's folder.
                drive.place_file(workspace, file.id, parent)  # type: ignore[attr-defined]
        else:
            file = drive.create_file(workspace, project_doc(workspace, project, kind), DOCUMENT, text, tag,  # type: ignore[arg-type]
                                     parent)
        ids[column] = file.id
    values = project_fields(previous) | ids | {"projected_version": int(str(previous["version"])) + 1,
                                               "projection_status": "ready"}
    row = record(values, str(project_id), previous)
    view = project_view(workspace, row)
    event = entities.event(uuid5(project_id, f"projection/{previous['version']}"), actor, "project", str(project_id),
                           "projection", fingerprint(ids), str(project_id))
    store.save_rows(workspace, [("Projects", row, previous)], event)
    return view


def project_folder(store: WorkspaceRows, drive: DriveFiles, workspace: Workspace, actor: Principal,
                   project_id: UUID, column: str) -> str | None:
    """The project's Drive folder for new files, or None when the storage has no folder support."""
    from . import folders

    if not folders.supports(drive):
        return None
    return folders.project_folders(store, drive, workspace, actor, project_id)[column]  # type: ignore[arg-type]


def list_assets(workspace: Workspace, rows: list[Row], project_id: UUID | None, query: str,
                availability: Availability | None, archived: bool) -> list[dict[str, Any]]:
    from .tags import normalized

    items = []
    for row in rows:
        if project_id and row.get("project_id") != str(project_id):
            continue
        if bool(row.get("archived_at")) != archived:
            continue
        if availability and row.get("availability") != availability:
            continue
        if normalized(query) not in normalized(str(row.get("label"))):
            continue
        items.append(entities.view(workspace, ASSETS, row))
    return items
