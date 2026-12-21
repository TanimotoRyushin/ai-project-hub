import hashlib
import json
import time
from datetime import UTC, datetime
from threading import Lock
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
from google.auth.credentials import Credentials
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from typing import TYPE_CHECKING

from pydantic import ValidationError

from .models import HubError, Membership, Operation, Resource, StorageUnavailable, User, Workspace
from .records import Cell, Row, RowChange
from .schema import SYSTEM_TABS, WORKSPACE_TABS

if TYPE_CHECKING:
    from .assets import DriveFile

SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
DRIVE = "https://www.googleapis.com/drive/v3/files"
DOCS = "https://docs.googleapis.com/v1/documents"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FILE_FIELDS = "id,name,mimeType,version,trashed,size"
MAX_DOWNLOAD = 5 * 1024 * 1024
FOLDER = "application/vnd.google-apps.folder"
SPREADSHEET = "application/vnd.google-apps.spreadsheet"
DOCUMENT = "application/vnd.google-apps.document"



def fingerprint(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def now() -> str:
    return datetime.now(UTC).isoformat()


def row_cells(row: list[Cell]) -> dict[str, object]:
    cells = []
    for value in row:
        if value is None:
            cells.append({})
        else:
            kind = "boolValue" if isinstance(value, bool) else "stringValue" if isinstance(value, str) else "numberValue"
            cells.append({"userEnteredValue": {kind: value}})
    return {"values": cells}


def row_revision(value: Cell) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 1 or value % 1 != 0:
        raise StorageUnavailable()
    return int(value)


def record(
    fields: dict[str, Cell], id: str | None = None, previous: dict[str, Cell] | None = None
) -> dict[str, Cell]:
    timestamp = now()
    return {
        "id": id or str(uuid4()),
        "created_at": previous["created_at"] if previous else timestamp,
        "updated_at": timestamp,
        "version": row_revision(previous.get("version")) + 1 if previous else 1,
        "content_hash": fingerprint(fields),
        **fields,
    }


class GoogleAPI:
    def __init__(self, credentials: Credentials) -> None:
        self.credentials = credentials
        self.lock = Lock()

    def request(self, method: str, url: str, **options: Any) -> dict[str, Any]:
        try:
            response = self.send_with_retry(method, url, **options)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            raise StorageUnavailable() from None

    # Quota errors (429) were not applied, so any method may retry. Server errors retry only for reads.
    RETRY_DELAYS = (2.0, 5.0, 10.0, 20.0, 30.0)

    def send_with_retry(self, method: str, url: str, **options: Any) -> httpx.Response:
        for delay in (*self.RETRY_DELAYS, None):
            response = self.send(method, url, **options)
            retry = response.status_code == 429 or (method == "GET" and response.status_code in (500, 502, 503, 504))
            if not retry or delay is None:
                return response
            pause = response.headers.get("retry-after", "")
            time.sleep(min(float(pause), 60.0) if pause.isdigit() else delay)
        raise AssertionError("unreachable")

    def send(self, method: str, url: str, **options: Any) -> httpx.Response:
        try:
            headers: dict[str, str] = dict(options.pop("headers", {}))
            with self.lock:
                self.credentials.before_request(Request(), method, url, headers)
            return httpx.request(method, url, headers=headers, timeout=15, follow_redirects=False, **options)
        except (GoogleAuthError, httpx.HTTPError):
            raise StorageUnavailable() from None


class Book:
    def __init__(self, api: GoogleAPI, book_id: str, schema: dict[str, tuple[str, ...]]) -> None:
        self.api = api
        self.url = f"{SHEETS}/{book_id}"
        self.schema = schema

    def tabs(self) -> dict[str, int]:
        book = self.api.request("GET", self.url, params={"fields": "sheets(properties(sheetId,title))"})
        return {
            item["properties"]["title"]: item["properties"]["sheetId"] for item in book.get("sheets", [])
        }

    def is_empty_spreadsheet(self) -> bool:
        # Local setup only accepts a new book with one blank tab.
        data = self.api.request("GET", self.url, params={
            "fields": "sheets(properties(sheetType),data(rowData(values(userEnteredValue))))",
        })
        sheets = data.get("sheets", [])
        if len(sheets) != 1 or sheets[0].get("properties", {}).get("sheetType") != "GRID":
            return False
        return not any(
            cell.get("userEnteredValue")
            for grid in sheets[0].get("data", [])
            for row in grid.get("rowData", [])
            for cell in row.get("values", [])
        )

    def rows(self, tab: str) -> list[dict[str, Cell]]:
        return self.rows_many([tab])[tab]

    def rows_many(self, tabs: list[str]) -> dict[str, list[dict[str, Cell]]]:
        if not tabs:
            return {}
        data = self.api.request(
            "GET", self.url,
            params={
                "ranges": [f"'{tab}'" for tab in tabs],
                "fields": "sheets(properties(title),data(rowData(values(userEnteredValue))))",
            },
        )
        result = {}
        for sheet in data.get("sheets", []):
            tab = sheet["properties"]["title"]
            grid = sheet.get("data", [])
            rows = grid[0].get("rowData", []) if grid else []
            columns = self.schema[tab]
            values = [self._parse_row(item) for item in rows]
            if not values or tuple(values[0]) != columns:
                raise StorageUnavailable()
            result[tab] = [dict(zip(columns, row, strict=False)) for row in values[1:]]
        if set(result) != set(tabs):
            raise StorageUnavailable()
        return result

    @staticmethod
    def _parse_row(row: dict[str, Any]) -> list[Cell]:
        values = []
        for cell in row.get("values", []):
            value = cell.get("userEnteredValue", {})
            if "formulaValue" in value:
                raise StorageUnavailable()
            values.append(next(iter(value.values()), None))
        return values

    def batch(self, requests: list[dict[str, Any]]) -> None:
        if requests:
            self.api.request("POST", f"{self.url}:batchUpdate", json={"requests": requests})

    def append(self, tab: str, tab_id: int, item: dict[str, Cell]) -> dict[str, Any]:
        return {"appendCells": {
            "sheetId": tab_id, "rows": [row_cells([item.get(key) for key in self.schema[tab]])],
            "fields": "userEnteredValue",
        }}

    def update(self, tab: str, tab_id: int, index: int, item: dict[str, Cell]) -> dict[str, Any]:
        return {"updateCells": {
            "start": {"sheetId": tab_id, "rowIndex": index, "columnIndex": 0},
            "rows": [row_cells([item.get(key) for key in self.schema[tab]])], "fields": "userEnteredValue",
        }}

    def initialize(self, seeds: dict[str, list[dict[str, Cell]]]) -> None:
        tabs = self.tabs()
        self.rows_many([name for name in self.schema if name in tabs])
        requests: list[dict[str, Any]] = []
        next_id = max(tabs.values(), default=0) + 1
        for name, columns in self.schema.items():
            if name in tabs:
                continue
            tab_id = next_id
            next_id += 1
            requests.extend([
                {"addSheet": {"properties": {"sheetId": tab_id, "title": name, "gridProperties": {
                    "columnCount": max(26, len(columns)), "frozenRowCount": 1,
                }}}},
                {"updateCells": {"start": {"sheetId": tab_id}, "rows": [row_cells(list(columns))],
                                 "fields": "userEnteredValue"}},
                {"addProtectedRange": {"protectedRange": {
                    "range": {"sheetId": tab_id}, "description": "AI Project Hub", "warningOnly": False,
                }}},
            ])
            requests.extend(self.append(name, tab_id, row) for row in seeds.get(name, []))
        self.batch(requests)


def unique(rows: list[dict[str, Cell]], key: str, value: str) -> dict[str, Cell] | None:
    matches = [item for item in rows if item.get(key) == value]
    if len(matches) > 1:
        raise StorageUnavailable()
    return matches[0] if matches else None


class SheetsRegistry:
    def __init__(self, book: Book) -> None:
        self.book = book

    def user_for_uid(self, uid: str) -> User | None:
        row = unique(self.book.rows("Users"), "firebase_uid", uid)
        if not row:
            return None
        if not isinstance(row.get("active"), bool):
            raise StorageUnavailable()
        try:
            return User.model_validate(row)
        except ValidationError:
            raise StorageUnavailable() from None

    def uid_for_username(self, username: str) -> str | None:
        rows = self.book.rows("Users")
        row = unique(rows, "username", username)
        if not row or row.get("active") is not True:
            return None
        uid = row.get("firebase_uid")
        if not isinstance(uid, str) or not uid:
            raise StorageUnavailable()
        if unique(rows, "firebase_uid", uid) != row:
            raise StorageUnavailable()
        return uid

    def memberships(self, user: UUID) -> list[Membership]:
        rows = self.book.rows("Memberships")
        try:
            assigned = [row for row in rows if row.get("user_id") == str(user)]
            if any(not isinstance(row.get("active"), bool) for row in assigned):
                raise StorageUnavailable()
            members = [Membership.model_validate(row) for row in assigned]
            if len({member.workspace_id for member in members}) != len(members):
                raise StorageUnavailable()
            return members
        except ValidationError:
            raise StorageUnavailable() from None

    def workspace(self, workspace: UUID) -> Workspace | None:
        row = unique(self.book.rows("Workspaces"), "id", str(workspace))
        if not row:
            return None
        return self._workspace_record(row)

    @classmethod
    def _workspace_record(cls, row: dict[str, Cell]) -> Workspace:
        values = {key: value for key, value in row.items() if key in Workspace.model_fields}
        if "instructions" in values and values["instructions"] is None:
            values["instructions"] = ""
        try:
            workspace = Workspace.model_validate(values)
        except ValidationError:
            raise StorageUnavailable() from None
        revision = row_revision(row.get("version"))
        if row.get("content_hash") != fingerprint(cls.fields(workspace)):
            raise StorageUnavailable()
        workspace._revision = revision
        return workspace

    def operation(self, operation: UUID) -> Operation | None:
        matches = [
            item for item in self.book.rows("SystemLogs")
            if item.get("operation_id") == str(operation) and item.get("event") == "initialize_workspace"
        ]
        if not matches:
            return None
        try:
            value = Operation.model_validate_json(str(matches[-1]["result"]))
            if value.id != operation:
                raise StorageUnavailable()
            return value
        except (KeyError, ValidationError):
            raise StorageUnavailable() from None

    def initialization(self, workspace: UUID) -> Operation | None:
        entries = [
            row for row in self.book.rows("SystemLogs")
            if row.get("workspace_id") == str(workspace) and row.get("event") == "initialize_workspace"
        ]
        if not entries:
            return None
        try:
            value = Operation.model_validate_json(str(entries[-1]["result"]))
            if value.workspace_id != workspace or any(row.get("operation_id") != str(value.id) for row in entries):
                raise StorageUnavailable()
            return value
        except (KeyError, ValidationError):
            raise StorageUnavailable() from None

    @staticmethod
    def event(operation: Operation) -> dict[str, Cell]:
        return record({
            "operation_id": str(operation.id), "actor_id": str(operation.actor_id),
            "workspace_id": str(operation.workspace_id), "event": "initialize_workspace",
            "state": "applied" if operation.state == "ready" else operation.state,
            "payload_hash": operation.request_hash, "result": operation.model_dump_json(),
        })

    @staticmethod
    def fields(workspace: Workspace) -> dict[str, Cell]:
        return workspace.model_dump(mode="json", exclude={"id"})

    def reserve(self, workspace: Workspace, member: Membership, operation: Operation) -> None:
        tabs = self.book.tabs()
        self.book.batch([
            {"createDeveloperMetadata": {"developerMetadata": {
                "metadataId": 1 + operation.id.int % (2**31 - 1),
                "metadataKey": "hubWorkspaceReservation", "metadataValue": str(operation.id),
                "location": {"spreadsheet": True}, "visibility": "DOCUMENT",
            }}},
            self.book.append("Workspaces", tabs["Workspaces"], record(self.fields(workspace), str(workspace.id))),
            self.book.append("Memberships", tabs["Memberships"], record(member.model_dump(mode="json"))),
            self.book.append("SystemLogs", tabs["SystemLogs"], self.event(operation)),
        ])

    def checkpoint(self, workspace: Workspace, operation: Operation) -> None:
        tabs = self.book.tabs()
        rows = self.book.rows("Workspaces")
        previous = unique(rows, "id", str(workspace.id))
        if previous is None or self._workspace_record(previous)._revision != workspace._revision:
            raise StorageUnavailable()
        updated = record(self.fields(workspace), str(workspace.id), previous)
        self.book.batch([
            self.book.update(
                "Workspaces", tabs["Workspaces"], rows.index(previous) + 1,
                updated,
            ),
            self.book.append("SystemLogs", tabs["SystemLogs"], self.event(operation)),
        ])
        confirmed = self.workspace(workspace.id)
        if confirmed is None or confirmed._revision != updated["version"] or self.fields(confirmed) != self.fields(workspace):
            raise StorageUnavailable()
        workspace._revision = confirmed._revision

    def storage_subject(self, workspace: UUID) -> str | None:
        row = unique(self.book.rows("StorageConnections"), "workspace_id", str(workspace))
        if not row or row.get("status") != "active":
            return None
        subject = row.get("google_sub")
        if not isinstance(subject, str) or not subject:
            raise StorageUnavailable()
        return subject

    def record_connection(self, workspace: UUID, owner: UUID, subject: str, scopes: list[str]) -> None:
        tab_name = "StorageConnections"
        tab_id = self.book.tabs()[tab_name]
        rows = self.book.rows(tab_name)
        previous = unique(rows, "workspace_id", str(workspace))
        if previous and previous.get("google_sub") != subject:
            raise StorageUnavailable()
        values = {
            "workspace_id": str(workspace), "user_id": str(owner), "google_sub": subject,
            "account_label": "Google", "credential_ref": f"local-oauth/{workspace}",
            "scopes": json.dumps(scopes), "status": "active", "authorized_at": now(),
        }
        entry = record(values, str(previous["id"]) if previous else None, previous)
        request = (
            self.book.update(tab_name, tab_id, rows.index(previous) + 1, entry) if previous
            else self.book.append(tab_name, tab_id, entry)
        )
        self.book.batch([request])


def default_settings() -> dict[str, list[dict[str, object]]]:
    return {
        "statuses": [
            {"key": "todo", "label": "未着手", "color": "#64748B", "order": 0, "default": True, "completed": False},
            {"key": "in_progress", "label": "進行中", "color": "#2563EB", "order": 1, "default": False, "completed": False},
            {"key": "done", "label": "完了", "color": "#15803D", "order": 2, "default": False, "completed": True},
        ],
        "priorities": [
            {"key": "low", "label": "低", "color": "#64748B", "order": 0, "default": False},
            {"key": "normal", "label": "通常", "color": "#2563EB", "order": 1, "default": True},
            {"key": "high", "label": "高", "color": "#DC2626", "order": 2, "default": False},
        ],
    }


class GoogleWorkspaceStorage:
    def __init__(self, api: GoogleAPI, environment: str, root: str | None) -> None:
        self.api = api
        self.environment = environment
        self.root = root

    def read_rows(self, workspace: Workspace, names: list[str]) -> dict[str, list[dict[str, Cell]]]:
        book = self.management_book(workspace)
        return book.rows_many(names)

    def management_book(self, workspace: Workspace) -> Book:
        if not workspace.management_sheet_id:
            raise StorageUnavailable()
        return Book(self.api, workspace.management_sheet_id, WORKSPACE_TABS)

    def save_rows(self, workspace: Workspace, changes: list[RowChange], event: Row) -> None:
        book = self.management_book(workspace)
        tabs = book.tabs()
        current = book.rows_many(sorted({tab for tab, _, _ in changes}))
        requests = []
        for tab, row, previous in changes:
            stored = unique(current[tab], "id", str(row["id"]))
            if stored != previous:
                raise HubError("conflict", 409, "レコードが更新されています")
            if previous is None:
                requests.append(book.append(tab, tabs[tab], row))
            else:
                index = current[tab].index(previous) + 1
                requests.append(book.update(tab, tabs[tab], index, row))
        requests.append(book.append("ActivityLogs", tabs["ActivityLogs"], event))
        book.batch(requests)

    def markers(self, operation: UUID, kind: Resource) -> dict[str, str]:
        return {"hubEnvironment": self.environment, "hubOperation": str(operation), "hubResource": kind}

    def find(self, kind: Resource, workspace: Workspace, operation: UUID) -> str | None:
        markers = self.markers(operation, kind)
        clauses = [f"appProperties has {{ key='{key}' and value='{value}' }}" for key, value in markers.items()]
        parent = (self.root or "root") if kind == "drive_folder_id" else workspace.drive_folder_id
        mime = FOLDER if kind == "drive_folder_id" else SPREADSHEET
        clauses.extend(["trashed=false", f"'{parent}' in parents", f"mimeType='{mime}'"])
        response = self.api.request("GET", DRIVE, params={
            "q": " and ".join(clauses), "fields": "nextPageToken,files(id)", "pageSize": 2,
        })
        files = response.get("files", [])
        if response.get("nextPageToken") or len(files) > 1:
            raise StorageUnavailable()
        return files[0]["id"] if files else None

    def create(self, kind: Resource, workspace: Workspace, operation: UUID) -> str:
        folder = kind == "drive_folder_id"
        data = {
            "name": workspace.name if folder else "Management",
            "mimeType": FOLDER if folder else SPREADSHEET,
            "parents": [(self.root or "root") if folder else workspace.drive_folder_id],
            "appProperties": self.markers(operation, kind),
        }
        return self.api.request("POST", DRIVE, params={"fields": "id"}, json=data)["id"]

    def initialize(self, workspace: Workspace, operation: UUID) -> None:
        if workspace.management_sheet_id is None:
            raise StorageUnavailable()
        book = Book(self.api, workspace.management_sheet_id, WORKSPACE_TABS)
        settings = default_settings()
        book.initialize({"Settings": [
            record({"key": key, "value": json.dumps(value, ensure_ascii=False)}, str(uuid5(NAMESPACE_URL, f"{workspace.id}/{key}")))
            for key, value in settings.items()
        ]})
        tabs = book.rows_many(list(WORKSPACE_TABS))
        for key in settings:
            if unique(tabs["Settings"], "key", key) is None:
                raise StorageUnavailable()


    # Drive files for assets and Docs projection. drive.file only reaches files the app created or was given.
    def _drive_json(self, response: httpx.Response) -> dict[str, Any]:
        if response.status_code in (403, 404):
            raise HubError("drive_access_denied", 403, "Driveのファイルにアクセスできません")
        try:
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            raise StorageUnavailable() from None

    @staticmethod
    def _drive_file(data: dict[str, Any]) -> "DriveFile":
        from .assets import DriveFile

        if data.get("trashed"):
            raise HubError("drive_access_denied", 403, "Driveのファイルはゴミ箱にあります")
        return DriveFile(id=data["id"], name=data.get("name", ""), mime_type=data.get("mimeType", ""),
                         revision=str(data.get("version", "")))

    def file_info(self, workspace: Workspace, file_id: str) -> "DriveFile":
        data = self._drive_json(self.api.send("GET", f"{DRIVE}/{file_id}", params={"fields": FILE_FIELDS}))
        if int(data.get("size") or 0) > MAX_DOWNLOAD:
            raise HubError("payload_too_large", 413, "資料が取得上限を超えています")
        return self._drive_file(data)

    def read_file(self, workspace: Workspace, file: "DriveFile") -> str:
        exports = {DOCUMENT: "text/plain", SPREADSHEET: "text/csv"}
        if file.mime_type in exports:
            response = self.api.send("GET", f"{DRIVE}/{file.id}/export", params={"mimeType": exports[file.mime_type]})
        else:
            response = self.api.send("GET", f"{DRIVE}/{file.id}", params={"alt": "media"})
        if response.status_code in (403, 404):
            raise HubError("drive_access_denied", 403, "Driveのファイルにアクセスできません")
        if response.is_error:
            raise StorageUnavailable()
        if len(response.content) > MAX_DOWNLOAD:
            raise HubError("payload_too_large", 413, "資料が取得上限を超えています")
        try:
            return response.content.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HubError("unsupported_media", 415, "UTF-8のテキストとして読み取れません") from None

    def find_marked(self, workspace: Workspace, markers: dict[str, str]) -> "DriveFile | None":
        if not workspace.drive_folder_id:
            raise StorageUnavailable()
        # Markers name the workspace and resource, so the search is not limited to one folder:
        # files created before project folders existed are still found (and then moved).
        files = self._marked(markers, f"mimeType!='{FOLDER}'")
        return self._drive_file(files[0]) if files else None

    def _marked(self, markers: dict[str, str], kind: str) -> list[dict[str, Any]]:
        tags = {"hubEnvironment": self.environment, **markers}
        clauses = [f"appProperties has {{ key='{key}' and value='{value}' }}" for key, value in tags.items()]
        clauses += ["trashed=false", kind]
        response = self.api.request("GET", DRIVE, params={
            "q": " and ".join(clauses), "fields": f"nextPageToken,files({FILE_FIELDS})", "pageSize": 2,
        })
        files = response.get("files", [])
        if response.get("nextPageToken") or len(files) > 1:
            raise StorageUnavailable()
        return files

    def find_folder(self, workspace: Workspace, markers: dict[str, str]) -> str | None:
        if not workspace.drive_folder_id:
            raise StorageUnavailable()
        files = self._marked(markers, f"mimeType='{FOLDER}'")
        return str(files[0]["id"]) if files else None

    def create_folder(self, workspace: Workspace, name: str, parent: str | None, markers: dict[str, str]) -> str:
        if not workspace.drive_folder_id:
            raise StorageUnavailable()
        data = {"name": name, "mimeType": FOLDER, "parents": [parent or workspace.drive_folder_id],
                "appProperties": {"hubEnvironment": self.environment, **markers}}
        return str(self._drive_json(self.api.send_with_retry("POST", DRIVE, params={"fields": "id"}, json=data))["id"])

    def rename_file(self, workspace: Workspace, file_id: str, name: str) -> None:
        self._drive_json(self.api.send_with_retry("PATCH", f"{DRIVE}/{file_id}", params={"fields": "id"},
                                                  json={"name": name}))

    def place_file(self, workspace: Workspace, file_id: str, parent: str) -> None:
        current = self._drive_json(self.api.send_with_retry("GET", f"{DRIVE}/{file_id}", params={"fields": "parents"}))
        parents = [str(item) for item in current.get("parents", [])]
        if parent in parents:
            return
        params = {"addParents": parent, "fields": "id"}
        if parents:
            params["removeParents"] = ",".join(parents)
        self._drive_json(self.api.send_with_retry("PATCH", f"{DRIVE}/{file_id}", params=params, json={}))

    def create_file(self, workspace: Workspace, name: str, mime_type: str, text: str,
                    markers: dict[str, str], parent: str | None = None) -> "DriveFile":
        if not workspace.drive_folder_id:
            raise StorageUnavailable()
        metadata = {"name": name, "mimeType": mime_type, "parents": [parent or workspace.drive_folder_id],
                    "appProperties": {"hubEnvironment": self.environment, **markers}}
        boundary = f"hub-{uuid4().hex}"
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
                f"{json.dumps(metadata, ensure_ascii=False)}\r\n--{boundary}\r\n"
                f"Content-Type: text/plain; charset=UTF-8\r\n\r\n{text}\r\n--{boundary}--").encode()
        response = self.api.send("POST", UPLOAD, params={"uploadType": "multipart", "fields": FILE_FIELDS},
                                 headers={"Content-Type": f"multipart/related; boundary={boundary}"}, content=body)
        return self._drive_file(self._drive_json(response))

    def update_file(self, workspace: Workspace, file_id: str, text: str) -> "DriveFile":
        response = self.api.send("PATCH", f"{UPLOAD}/{file_id}", params={"uploadType": "media", "fields": FILE_FIELDS},
                                 headers={"Content-Type": "text/plain; charset=UTF-8"}, content=text.encode())
        return self._drive_file(self._drive_json(response))
