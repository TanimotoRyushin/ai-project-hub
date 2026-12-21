"""Per-project Drive folders: <workspace>/projects/<project>/{assets,documents}.

Folders are found by appProperties markers before they are created, so a lost response or a rerun never
duplicates them. Their IDs are saved on the project row; names are for display only.
"""
from typing import Any, Protocol
from uuid import UUID, uuid5

from . import entities
from .google import fingerprint, record
from .models import Principal, Workspace
from .records import WorkspaceRows

COLUMNS = ("folder_id", "assets_folder_id", "documents_folder_id")
MAX_NAME = 100


class DriveFolders(Protocol):
    def find_folder(self, workspace: Workspace, markers: dict[str, str]) -> str | None: ...
    def create_folder(self, workspace: Workspace, name: str, parent: str | None, markers: dict[str, str]) -> str: ...
    def rename_file(self, workspace: Workspace, file_id: str, name: str) -> None: ...
    def place_file(self, workspace: Workspace, file_id: str, parent: str) -> None: ...


def supports(drive: object) -> bool:
    return all(hasattr(drive, name) for name in ("find_folder", "create_folder", "rename_file", "place_file"))


def folder_name(name: object) -> str:
    text = " ".join(str(name or "").split()) or "無題のプロジェクト"
    return text[:MAX_NAME]


def tag(workspace: Workspace, kind: str, value: str) -> dict[str, str]:
    return {"hubWorkspace": str(workspace.id), "hubResource": kind, "hubKey": value}


def ensure(drive: DriveFolders, workspace: Workspace, kind: str, value: str, name: str, parent: str | None) -> str:
    markers = tag(workspace, kind, value)
    return drive.find_folder(workspace, markers) or drive.create_folder(workspace, name, parent, markers)


def project_folders(store: WorkspaceRows, drive: DriveFolders, workspace: Workspace, actor: Principal | None,
                    project_id: UUID) -> dict[str, str]:
    """Return the project's folder IDs, creating the folders and saving the IDs when any is missing."""
    from .projects import project_fields

    rows = store.read_rows(workspace, ["Projects"])
    previous = entities.active_project(rows, project_id) if actor else entities.find(rows["Projects"], project_id)
    if previous is None:
        return {}
    if all(previous.get(column) for column in COLUMNS):
        return {column: str(previous[column]) for column in COLUMNS}
    key = str(project_id)
    root = ensure(drive, workspace, "projects-folder", "root", "projects", None)
    folder = ensure(drive, workspace, "project-folder", key, folder_name(previous.get("name")), root)
    ids = {
        "folder_id": folder,
        "assets_folder_id": ensure(drive, workspace, "project-assets", key, "assets", folder),
        "documents_folder_id": ensure(drive, workspace, "project-documents", key, "documents", folder),
    }
    values = project_fields(previous) | ids
    row = record(values, key, previous)
    event = entities.event(uuid5(project_id, f"folders/{previous['version']}"), actor, "project", key,
                           "folders", fingerprint(ids), key)
    store.save_rows(workspace, [("Projects", row, previous)], event)
    return ids


def rename(drive: DriveFolders, workspace: Workspace, project: dict[str, Any]) -> None:
    if project.get("folder_id"):
        drive.rename_file(workspace, str(project["folder_id"]), folder_name(project.get("name")))
