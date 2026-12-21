import argparse
from uuid import UUID

from hub.config import Config
from hub.google import DOCS, DOCUMENT, DRIVE, SHEETS, GoogleWorkspaceStorage, SheetsRegistry
from hub.main import system_book
from hub.models import StorageUnavailable
from hub.oauth import OAuthStorage
from hub.schema import WORKSPACE_TABS


def verify(workspace_id: UUID) -> None:
    config = Config.from_env()
    if config.mode != "google":
        raise ValueError("Use a dedicated Google test environment")
    registry = SheetsRegistry(system_book(config))
    workspace = registry.workspace(workspace_id)
    if (
        not workspace or workspace.provisioning != "ready"
        or not workspace.drive_folder_id or not workspace.management_sheet_id
    ):
        raise ValueError("Use a ready test workspace")
    client_id, client_secret = config.oauth_client_settings()
    store = OAuthStorage(
        config.local_secrets, config.environment, client_id, client_secret,
        f"{config.base_url}/api/v1/auth/storage/callback", config.drive_root, registry,
    )
    connection = store.connection(workspace_id)
    if not isinstance(connection, GoogleWorkspaceStorage):
        raise ValueError("Connect storage for the test workspace first")
    operation = registry.initialization(workspace_id)
    if operation is None:
        raise ValueError("The workspace does not have an initialization record")
    connection.initialize(workspace, operation.id)
    api = connection.api
    management = api.request("GET", f"{SHEETS}/{workspace.management_sheet_id}", params={
        "fields": "sheets(properties(sheetId,title),protectedRanges(range,warningOnly,unprotectedRanges))",
    })
    protected = {
        tab["properties"]["title"] for tab in management["sheets"]
        if any(
            protection.get("range") == {"sheetId": tab["properties"]["sheetId"]}
            and not protection.get("warningOnly") and not protection.get("unprotectedRanges")
            for protection in tab.get("protectedRanges", [])
        )
    }
    if not WORKSPACE_TABS.keys() <= protected:
        raise StorageUnavailable()
    file = api.request("POST", DRIVE, params={"fields": "id"}, json={
        "name": "AI Project Hub Phase 1 test",
        "mimeType": DOCUMENT,
        "parents": [workspace.drive_folder_id],
    })
    file_id = file["id"]
    try:
        text = "Phase 1 test document"
        api.request("POST", f"{DOCS}/{file_id}:batchUpdate", json={"requests": [
            {"insertText": {"location": {"index": 1}, "text": text}},
        ]})
        doc = api.request("GET", f"{DOCS}/{file_id}")
        paragraphs = doc["body"]["content"]
        actual = "".join(
            element.get("textRun", {}).get("content", "")
            for paragraph in paragraphs for element in paragraph.get("paragraph", {}).get("elements", [])
        )
        if text not in actual:
            raise StorageUnavailable()
    finally:
        api.request("PATCH", f"{DRIVE}/{file_id}", params={"fields": "id,trashed"}, json={"trashed": True})


def main() -> None:
    parser = argparse.ArgumentParser(description="Check Sheets and create, read, then trash a synthetic test Doc.")
    parser.add_argument("test_workspace_id", type=UUID)
    args = parser.parse_args()
    try:
        verify(args.test_workspace_id)
    except (StorageUnavailable, KeyError):
        parser.exit(1, "Google API verification failed. Check the dedicated test workspace for the test document.\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    print("Google Sheets and Docs verified.")


if __name__ == "__main__":
    main()
