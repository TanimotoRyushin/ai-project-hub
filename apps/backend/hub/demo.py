import json
from typing import TYPE_CHECKING
from uuid import UUID

from .google import FOLDER, Cell, default_settings, record, unique
from .schema import WORKSPACE_TABS
from .records import Row, RowChange
from .models import HubError, Membership, Operation, Resource, User, Workspace
from .service import StorageConnection

if TYPE_CHECKING:
    from .assets import DriveFile

DEMO_USER = User(id=UUID("7085703b-09e8-4d20-b404-f60e1916f747"), display_name="デモ Owner")


class MemoryRegistry:
    def __init__(self) -> None:
        self.users = {"demo-owner": DEMO_USER}
        self.workspaces: dict[UUID, Workspace] = {}
        self.members: list[Membership] = []
        self.operations: dict[UUID, Operation] = {}

    def user_for_uid(self, uid: str) -> User | None:
        return self.users.get(uid)

    def memberships(self, user: UUID) -> list[Membership]:
        return [member for member in self.members if member.user_id == user]

    def workspace(self, workspace: UUID) -> Workspace | None:
        value = self.workspaces.get(workspace)
        return value.model_copy(deep=True) if value else None

    def operation(self, operation: UUID) -> Operation | None:
        value = self.operations.get(operation)
        return value.model_copy(deep=True) if value else None

    def initialization(self, workspace: UUID) -> Operation | None:
        return next((value.model_copy(deep=True) for value in self.operations.values()
                     if value.workspace_id == workspace), None)

    def reserve(self, workspace: Workspace, member: Membership, operation: Operation) -> None:
        self.checkpoint(workspace, operation)
        self.members.append(member)

    def checkpoint(self, workspace: Workspace, operation: Operation) -> None:
        self.workspaces[workspace.id] = workspace.model_copy(deep=True)
        self.operations[operation.id] = operation.model_copy(deep=True)


class DemoStorage:
    def __init__(self) -> None:
        self.books: dict[UUID, dict[str, list[dict[str, Cell]]]] = {}
        self.connected: set[UUID] = set()
        self.resources: dict[tuple[UUID, Resource], str] = {}
        self._drive: dict[str, dict[str, object]] = {}

    def connection(self, workspace: UUID) -> StorageConnection | None:
        return self if workspace in self.connected else None

    def find(self, kind: Resource, workspace: Workspace, operation: UUID) -> str | None:
        return self.resources.get((operation, kind))

    def create(self, kind: Resource, workspace: Workspace, operation: UUID) -> str:
        value = f"demo-{kind}-{operation}"
        self.resources[operation, kind] = value
        return value

    def initialize(self, workspace: Workspace, operation: UUID) -> None:
        if workspace.id not in self.books:
            book: dict[str, list[dict[str, Cell]]] = {name: [] for name in WORKSPACE_TABS}
            book["Settings"] = [record({"key": key, "value": json.dumps(value)})
                                for key, value in default_settings().items()]
            self.books[workspace.id] = book

    def read_rows(self, workspace: Workspace, names: list[str]) -> dict[str, list[dict[str, Cell]]]:
        return {name: self.books[workspace.id][name] for name in names}

    def save_rows(self, workspace: Workspace, changes: list[RowChange], event: Row) -> None:
        book = self.books[workspace.id]
        for tab, row, previous in changes:
            if unique(book[tab], "id", str(row["id"])) != previous:
                raise HubError("conflict", 409, "レコードが更新されています")
        for tab, row, previous in changes:
            if previous is None:
                book[tab].append(row)
            else:
                book[tab][book[tab].index(previous)] = row
        book["ActivityLogs"].append(event)

    # Drive files kept in memory. Tests add reference files with add_drive_file.
    def drive(self) -> dict[str, dict[str, object]]:
        return self._drive

    def add_drive_file(self, workspace: UUID, name: str, mime_type: str, text: str) -> str:
        file_id = f"demo-file-{len(self.drive()) + 1:06d}"
        self.drive()[file_id] = {"workspace": workspace, "name": name, "mime_type": mime_type, "text": text,
                                 "version": 1, "markers": {}, "parent": None}
        return file_id

    def _file(self, workspace: Workspace, file_id: str) -> "DriveFile":
        from .assets import DriveFile

        item = self.drive().get(file_id)
        if item is None or item["workspace"] != workspace.id:
            raise HubError("drive_access_denied", 403, "Driveのファイルにアクセスできません")
        return DriveFile(id=file_id, name=str(item["name"]), mime_type=str(item["mime_type"]),
                         revision=str(item["version"]))

    def file_info(self, workspace: Workspace, file_id: str) -> "DriveFile":
        return self._file(workspace, file_id)

    def read_file(self, workspace: Workspace, file: "DriveFile") -> str:
        self._file(workspace, file.id)
        return str(self.drive()[file.id]["text"])

    def find_marked(self, workspace: Workspace, markers: dict[str, str]) -> "DriveFile | None":
        for file_id, item in self.drive().items():
            if item["workspace"] == workspace.id and item["markers"] == markers and item["mime_type"] != FOLDER:
                return self._file(workspace, file_id)
        return None

    def create_file(self, workspace: Workspace, name: str, mime_type: str, text: str,
                    markers: dict[str, str], parent: str | None = None) -> "DriveFile":
        file_id = self.add_drive_file(workspace.id, name, mime_type, text)
        self.drive()[file_id] |= {"markers": dict(markers), "parent": parent}
        return self._file(workspace, file_id)

    def find_folder(self, workspace: Workspace, markers: dict[str, str]) -> str | None:
        for file_id, item in self.drive().items():
            if item["workspace"] == workspace.id and item["markers"] == markers and item["mime_type"] == FOLDER:
                return file_id
        return None

    def create_folder(self, workspace: Workspace, name: str, parent: str | None, markers: dict[str, str]) -> str:
        file_id = self.add_drive_file(workspace.id, name, FOLDER, "")
        self.drive()[file_id] |= {"markers": dict(markers), "parent": parent}
        return file_id

    def rename_file(self, workspace: Workspace, file_id: str, name: str) -> None:
        self._file(workspace, file_id)
        self.drive()[file_id]["name"] = name

    def place_file(self, workspace: Workspace, file_id: str, parent: str) -> None:
        self._file(workspace, file_id)
        self.drive()[file_id]["parent"] = parent

    def update_file(self, workspace: Workspace, file_id: str, text: str) -> "DriveFile":
        self._file(workspace, file_id)
        item = self.drive()[file_id]
        item["text"] = text
        item["version"] = int(str(item["version"])) + 1
        return self._file(workspace, file_id)
